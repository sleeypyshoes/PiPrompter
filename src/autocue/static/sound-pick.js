/*
 * Hearing a recording's sound: as recorded, cleaned, and enhanced online, at the same spot, and choosing the one the edit
 * uses. One player, drawn by the prompter and by the remote.
 *
 * SoundPick(box, { pre, button, toast(text, level), adjust(), closed(), busy(), sure, send(message) })
 *   open(stamp)/close()   nothing is asked of the prompter, and nothing plays, while it is closed
 *   fresh()               the work on the recordings moved on: what is there may have changed
 *   isOpen(); back()      one step back: out of the comparing, else closed
 *
 * Compare (samples.py): about 15 seconds of the recording at each strength, made by the prompter, all playing at once with one
 * let through, so changing between them never starts it over. Only "Use this one" does anything to the recording.
 *
 * The controls are drawn once and changed in place, so the controller's highlight stays where it is. The original is always
 * there, and nobody has to choose: without a choice the edit uses the cleaned.
 */
'use strict';
// Sizes are in em: each page sets its own on the box. Colours are the theme's
document.head.insertAdjacentHTML('beforeend', `<style>
    .sn-pop { position: fixed; inset: 0; display: flex; align-items: center; justify-content: center; padding: 1em; background: color-mix(in srgb, var(--gg-picture) 70%, transparent); color: var(--gg-text); font-size: 16px; line-height: 1.4; }
    .sn-pop[hidden], .sn-pop [hidden] { display: none !important; }
    .sn-card { box-sizing: border-box; width: 100%; max-width: 40em; max-height: 100%; overflow-y: auto; background: var(--gg-panel); border: 1px solid var(--gg-line); border-radius: 0.75em; padding: 1.1em; display: flex; flex-direction: column; gap: 0.8em; }
    .sn-card p { margin: 0; }
    .sn-card button { min-height: max(44px, 2.8em); font-size: 1em; font-weight: 700; text-transform: none; letter-spacing: 0; }
    .sn-top { display: flex; align-items: center; gap: 0.8em; } .sn-top b { flex: 1; min-width: 0; overflow-wrap: anywhere; font-size: 1.1em; }
    .sn-kinds { display: flex; gap: 0.5em; } .sn-kinds button { flex: 1; min-width: 0; padding-left: 0.3em; padding-right: 0.3em; }
    .sn-kinds button.on, .sn-card button.sn-go:not(:disabled) { background: var(--gg-accent); border-color: var(--gg-accent); color: var(--gg-on-accent); }
    .sn-say, .sn-note, .sn-parts span, .sn-time { color: var(--gg-muted); }
    .sn-play { display: flex; align-items: center; gap: 0.8em; } .sn-play button { min-width: 5em; }
    .sn-wave { position: relative; flex: 1; min-width: 0; height: 4em; border-radius: 0.4em; background: var(--gg-bg); }
    .sn-wave canvas { position: absolute; inset: 0; width: 100%; height: 100%; box-sizing: border-box; border: 0 solid var(--gg-line-strong, var(--gg-muted)); color: var(--gg-accent-text); }
    .sn-wave input { position: absolute; inset: 0; width: 100%; height: 100%; margin: 0; opacity: 0; cursor: pointer; touch-action: none; }
    .sn-wave:focus-within, .sn-wave:has(.pad-focus) { outline: 0.2em solid var(--gg-accent-text); outline-offset: 0.15em; }
    .sn-wave:has(.pad-editing) { outline-style: dashed; }
    .sn-time { font-variant-numeric: tabular-nums; white-space: nowrap; }
    .sn-parts, .sn-acts, .sn-more { display: flex; flex-wrap: wrap; align-items: center; gap: 0.6em; } .sn-acts button { flex: 1; }
    .sn-note { min-height: 2.8em; }
    .sn-cmp { display: flex; flex-direction: column; gap: 0.8em; } .sn-cmp progress { width: 100%; height: 0.6em; accent-color: var(--gg-accent); }
    .sn-hear { background: var(--gg-bg); border-radius: 0.5em; padding: 0.7em 0.9em; } .sn-hear b { display: block; font-size: 1.7em; line-height: 1.2; } .sn-hear span { color: var(--gg-muted); }
    .sn-ways { display: grid; grid-template-columns: repeat(auto-fit, minmax(8em, 1fr)); gap: 0.5em; } .sn-ways button { padding: 0 0.3em; }
    .sn-ways button.on { background: var(--gg-accent); border-color: var(--gg-accent); color: var(--gg-on-accent); }
    .sn-from { display: flex; flex-wrap: wrap; align-items: center; gap: 0.6em; } .sn-from input { flex: 1; min-width: 8em; min-height: 44px; accent-color: var(--gg-accent); } .sn-from span { color: var(--gg-muted); font-variant-numeric: tabular-nums; }
    .sn-ai { border-top: 1px solid var(--gg-line); padding-top: 0.8em; display: flex; flex-direction: column; gap: 0.6em; }
    @media (max-width: 520px) { .sn-pop { padding: 0; align-items: flex-end; } .sn-card { max-width: none; border-radius: 0.75em 0.75em 0 0; padding-bottom: calc(1.1em + env(safe-area-inset-bottom)); }
        .sn-play { flex-wrap: wrap; } .sn-wave { order: -1; flex: 1 0 100%; height: 5em; } .sn-time { margin-left: auto; } }
    .sn-said:not([hidden]) { display: grid; grid-template-columns: auto 1fr auto; cursor: default; padding: 0.3em 0 0.5em 0.9em; }
    .sn-said > span { grid-column: 1 / 3; } .sn-said > button { grid-row: 2; justify-self: start; color: var(--gg-text); font-weight: 700; padding: 0 1em; min-height: 44px; }
    .sn-said > button.sn-x { grid-area: 1 / 3; width: 3.4em; padding: 0; color: var(--gg-muted); }
    .sn-said > button.sn-main { color: var(--gg-accent-text); padding-left: 0; }
</style>`);
/*
 * The message that sound was cleaned: one small card whatever number were, with Listen and Keep. Never during a read, gone by
 * itself after a while, and nothing waits for it. Closing it anywhere closes it everywhere.
 * SoundSaid(host, { reading(), listen(stamp), changed() }): set(waiting) a `clean_check` message; show() after a read; close()
 */
function SoundSaid(host, use) {
    const STAYS = 30000, card = document.createElement('div'), say = document.createElement('span');
    let waiting = [], timer = null, seen = '';
    try { seen = localStorage.getItem('autocue.soundSaid') || ''; } catch (e) { /* private mode */ }
    card.className = 'toast info sn-said'; card.id = 'sn-said'; card.hidden = true;
    card.setAttribute('role', 'status');
    const add = (words, cls, name, press) => {
        const b = document.createElement('button');
        b.type = 'button'; b.className = cls; b.id = 'sn-said-' + name; b.textContent = words;
        b.addEventListener('click', e => { e.stopPropagation(); press(); });
        card.append(b);
        return b;
    };
    card.append(say);
    add('Listen', 'sn-main', 'listen', () => { const last = waiting[waiting.length - 1]; api.close(); if (last) use.listen(last.stamp); });
    add('Keep', '', 'keep', () => api.close());
    add('\u2715', 'sn-x', 'x', () => api.close()).setAttribute('aria-label', 'Close');
    host.append(card);
    const key = () => waiting.map(w => w.stamp).join(' ');
    function hide() { clearTimeout(timer); timer = null; if (!card.hidden) { card.hidden = true; use.changed(); } }
    const api = {
        card,
        set(list) { waiting = Array.isArray(list) ? list : []; api.show(); },
        show() {
            if (!waiting.length || use.reading() || key() === seen) { hide(); return; }
            const n = waiting.length;
            say.textContent = n > 1 ? `The sound of ${n} sessions is cleaned.` : `Sound cleaned: ${waiting[0].name}`;
            if (timer) return;
            card.hidden = false;
            timer = setTimeout(() => { seen = key(); try { localStorage.setItem('autocue.soundSaid', seen); } catch (e) { /* private mode */ } hide(); }, STAYS);
            use.changed();
        },
        // false if it was not showing
        close() {
            if (card.hidden) return false;
            waiting = [];
            hide();
            fetch('/clean-check', { method: 'POST' }).catch(() => { /* the other screens let theirs go by themselves */ });
            return true;
        },
    };
    return api;
}
function SoundPick(box, use) {
    box.classList.add('sn-pop');
    const KINDS = ['raw', 'clean', 'enhanced'], NAMES = { raw: 'Original', clean: 'Cleaned', enhanced: 'Enhanced' };
    const SAYS = { raw: 'Exactly as it was recorded.', clean: 'Room noise taken out and the loudness evened, on the prompter.', enhanced: 'Cleaned online, which handles echo and noise better.' };
    const WAYS = { raw: 'Original', very_gentle: 'Very gentle', gentle: 'Gentle', standard: 'Full strength', enhanced: 'AI Enhance' };
    const id = name => use.pre + '-' + name, el = {};
    const btn = (name, text, more = '') => `<button type="button" class="${use.button}${more}" id="${id(name)}">${text}</button>`;
    box.innerHTML = `<div class="sn-card" role="dialog" aria-modal="true" aria-labelledby="${id('title')}">
        <div class="sn-top"><b id="${id('title')}"></b>${btn('close', 'Close')}</div>
        <div class="sn-cmp" id="${id('cmp')}" hidden>
            <p>Hear a short piece of this session at each strength, then pick the one you like.</p>
            <div class="sn-hear" aria-live="polite"><b id="${id('cmp-name')}"></b><span id="${id('cmp-say')}"></span></div>
            <div id="${id('cmp-making')}"><progress id="${id('cmp-bar')}" max="1" value="0"></progress></div>
            <div class="sn-ways" role="group" aria-label="Which strength to hear">${Object.keys(WAYS).map(k => btn('cmp-' + k, WAYS[k])).join('')}</div>
            <div class="sn-acts">${btn('cmp-play', 'Play')}${btn('cmp-use', 'Use this one', ' sn-go')}</div>
            <div class="sn-from" id="${id('cmp-from')}"><span id="${id('cmp-at')}"></span><input type="range" id="${id('cmp-move')}" min="0" step="1" aria-label="Which part of the session to hear">${btn('cmp-here', 'Hear this part')}</div>
            <p class="sn-note" id="${id('cmp-note')}" role="status"></p>
            <div class="sn-ai" id="${id('cmp-ai')}"><p><b>None of these right?</b> <span id="${id('cmp-ai-say')}"></span></p>${btn('cmp-send', 'Try AI Enhance')}</div>
            <div class="sn-more">${btn('cmp-all', 'Use for all new sessions')}${btn('cmp-back', 'Back')}</div>
        </div>
        <div class="sn-kinds" id="${id('kinds')}" role="group" aria-label="Which sound to hear">${KINDS.map(k => btn(k, NAMES[k])).join('')}</div>
        <p class="sn-say" id="${id('say')}"></p>
        <div class="sn-play" id="${id('play-row')}">
            ${btn('play', 'Play', ' sn-go')}
            <div class="sn-wave"><canvas id="${id('wave')}" aria-hidden="true"></canvas><input type="range" id="${id('at')}" min="0" max="1" step="1" value="0" aria-label="Where in the session"></div>
            <span class="sn-time" id="${id('time')}"></span>
        </div>
        <div class="sn-parts" id="${id('parts')}">${btn('prev', 'Part before')}<span id="${id('part')}"></span>${btn('next', 'Next part')}</div>
        <div class="sn-acts" id="${id('acts')}">${btn('compare', 'Compare strengths')}${btn('keep', '', ' sn-go')}${btn('enhance', 'Enhance online')}${btn('redo', 'Make the edit again')}</div>
        <p class="sn-note" id="${id('note')}" role="status"></p>
        <div class="sn-more" id="${id('more')}">${btn('adjust', 'Adjust the cleaning')}${btn('again', 'Clean again')}</div>
    </div>`;
    ['title', 'close', ...KINDS, 'say', 'play-row', 'play', 'wave', 'at', 'time', 'parts', 'prev', 'part', 'next', 'keep', 'enhance', 'note', 'adjust', 'again', 'kinds', 'acts', 'more', 'compare', 'redo', 'cmp', 'cmp-name', 'cmp-say', 'cmp-making', 'cmp-bar', ...Object.keys(WAYS).map(k => 'cmp-' + k), 'cmp-play', 'cmp-use', 'cmp-from', 'cmp-at', 'cmp-move', 'cmp-here', 'cmp-note', 'cmp-ai', 'cmp-ai-say', 'cmp-send', 'cmp-all', 'cmp-back']
        .forEach(n => { el[n] = document.getElementById(id(n)); });
    let stamp = null, now = null, kind = 'clean', run = 0, spot = 0, audio = null, coming = null, sending = false, armed = 0, asked = 0, timer = null, cmp = null;
    const text = (node, words) => { if (node.textContent !== words) node.textContent = words; };
    const clock = s => { s = Math.max(0, Math.floor(s)); return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0'); };
    const part = () => (now && now.runs[run]) || null;
    const lead = () => { const p = part(); return p ? Math.min(p.speech || 0, Math.max(0, p.seconds - 0.05)) : 0; };      // just before the first word
    const has = k => !!(part() && part().have[k]);
    const playing = () => !!(audio && !audio.paused && !audio.ended);

    function hush() {
        [audio, coming].forEach(a => { if (a) { a.pause(); a.removeAttribute('src'); a.load(); } });
        audio = coming = null;
    }
    // The prompter is told what plays here, so that an AI asked about "this bit" knows which
    let toldAt = 0;
    function tellPlaying(on) {
        if (!use.send || on && Date.now() - toldAt < 2000) return;
        toldAt = on ? Date.now() : 0;
        use.send({ type: 'page_playing', on, recording: stamp, at: Math.round(spot * 100) / 100 });
    }
    // The other version comes in where this one has got to, and this one only stops once it is ready: no gap to compare over
    function load(play) {
        const p = part();
        if (!p || !has(kind)) { hush(); draw(); return; }
        if (coming) { coming.pause(); coming.removeAttribute('src'); coming.load(); }
        const a = new Audio(), was = audio, k = kind;
        coming = a;
        a.oneSound = 'sound-pick';              // the two are one sound, for the moment both play (one-sound.js)
        a.preload = 'auto';
        a.volume = p.have[kind].gain;
        const start = () => {
            if (coming !== a) return;
            coming = null;
            audio = a;
            if (play && was && !was.paused) a.currentTime = Math.min(was.currentTime, p.seconds);
            const go = play ? a.play() : Promise.resolve();
            if (was) was.pause();
            go.then(draw).catch(() => { use.toast('Could not play it', 'error'); draw(); });
        };
        a.addEventListener('loadedmetadata', () => {
            if (coming !== a) return;
            if (spot > 0.05) { a.addEventListener('seeked', start, { once: true }); a.currentTime = Math.min(spot, Math.max(0, p.seconds - 0.05)); } else start();
        }, { once: true });
        a.addEventListener('timeupdate', () => { if (audio === a && !a.seeking) { spot = a.currentTime; drawTime(); tellPlaying(!a.paused && !a.ended); } });
        a.addEventListener('pause', () => { if (audio === a) { tellPlaying(false); draw(); } });
        a.addEventListener('ended', () => { if (audio === a) { spot = lead(); a.currentTime = spot; draw(); } });
        a.addEventListener('error', () => { if (coming === a || audio === a) { if (coming === a) coming = null; else audio = null; use.toast('Could not play the ' + NAMES[k].toLowerCase() + ' sound', 'error'); draw(); } });
        a.src = `/recording-sound/${encodeURIComponent(stamp)}/${p.n}/${kind}`;
    }
    function drawTime() {
        const p = part(), end = p ? p.seconds : 0;
        text(el.time, clock(spot) + ' / ' + clock(end));
        if (Math.abs(Number(el.at.value) - spot) > 0.05) el.at.value = spot.toFixed(1);
        el.at.setAttribute('aria-valuetext', clock(spot));
        const c = el.wave, w = c.clientWidth, h = c.clientHeight, look = getComputedStyle(c), bars = p && p.have[kind] ? p.have[kind].bars : [];
        if (!w || !h) return;
        const dpr = window.devicePixelRatio || 1;
        if (c.width !== Math.round(w * dpr) || c.height !== Math.round(h * dpr)) { c.width = Math.round(w * dpr); c.height = Math.round(h * dpr); }
        const g = c.getContext('2d'), each = c.width / (bars.length || 1), gone = end ? spot / end * c.width : 0;
        g.clearRect(0, 0, c.width, c.height);
        bars.forEach((b, i) => {
            const tall = Math.max(2 * dpr, b / 100 * c.height * 0.92);
            g.fillStyle = (i + 0.5) * each <= gone ? look.color : look.borderLeftColor;
            g.fillRect(i * each, (c.height - tall) / 2, Math.max(1, each * 0.62), tall);
        });
        g.fillStyle = look.color;
        const line = Math.min(c.width - 2 * dpr, Math.max(0, gone - dpr)), knob = 7 * dpr;
        g.fillRect(line, 0, 2 * dpr, c.height);
        g.beginPath();                          // something to take hold of
        g.arc(Math.min(c.width - knob, Math.max(knob, line + dpr)), c.height / 2, knob, 0, 2 * Math.PI);
        g.fill();
    }
    function going(stage) { const s = now && now.stages[stage]; return !!s && (s.state === 'running' || (s.asked && s.state === 'waiting')); }
    function stageSay(stage, doing) {
        const s = now.stages[stage];
        return s.state === 'running' ? doing + (s.progress ? ' ' + Math.round(s.progress * 100) + '%' : '') + '. You can close this.' : doing + ' starts when the prompter is free. You can close this.';
    }
    function draw() {
        if (!stamp || !now) return;
        el.cmp.hidden = !cmp;
        ['kinds', 'say', 'acts', 'note', 'more'].forEach(n => { el[n].hidden = !!cmp; });
        if (cmp) { el['play-row'].hidden = el.parts.hidden = true; text(el.title, now.name ? 'Compare: ' + now.name : 'Compare'); cmpDraw(); return; }
        const p = part(), any = k => now.runs.some(r => r.have[k]);
        text(el.title, now.name ? 'Sound: ' + now.name : 'Sound');
        KINDS.forEach(k => {
            el[k].classList.toggle('on', k === kind);
            el[k].setAttribute('aria-pressed', String(k === kind));
            el[k].disabled = !any(k) && k !== 'enhanced';
            text(el[k], NAMES[k] + (now.used === k && any(k) ? ' ✓' : ''));
        });
        el['play-row'].hidden = !p || !has(kind);
        el.play.disabled = !!use.busy();
        text(el.play, playing() || (coming && audio) ? 'Pause' : 'Play');
        if (p) { el.at.max = String(Math.max(1, Math.ceil(p.seconds))); el.at.step = '0.1'; }
        el.parts.hidden = now.runs.length < 2 || !any(kind);
        text(el.part, `Part ${run + 1} of ${now.runs.length}`);
        el.prev.disabled = run < 1; el.next.disabled = run >= now.runs.length - 1;
        const e = now.enhance, making = going('enhance'), cleaning = going('clean');
        text(el.say, !now.runs.length ? 'No sound was kept for this session.' : any(kind) && !has(kind) ? NAMES[kind] + ' is not made for this part.' : any(kind) || kind !== 'enhanced' ? SAYS[kind] : 'Not made yet for this session.');
        el.keep.hidden = !any(kind);
        el.keep.disabled = sending || now.used === kind;
        text(el.keep, now.used === kind ? 'The edit uses this one' : kind === 'raw' ? 'Use the original' : 'Keep this one');
        el.enhance.hidden = kind !== 'enhanced' || any('enhanced') || !now.runs.length || now.off;
        el.enhance.disabled = sending || making;
        text(el.enhance, !e.key ? 'Set up enhancing' : armed ? `Yes, send it: ${e.minutes} min of credit` : 'Enhance online');
        el.compare.hidden = !now.runs.length || now.off;
        el.compare.disabled = sending || !!use.busy();
        el.redo.hidden = !now.oldEdit || !now.stages.conform;
        el.redo.disabled = sending || going('conform');
        el.adjust.hidden = kind !== 'clean';
        el.again.hidden = !now.runs.length || (any('clean') ? kind !== 'clean' : kind !== 'raw');
        text(el.again, any('clean') ? 'Clean again' : 'Clean this sound');
        el.again.disabled = sending || cleaning || !now.runs.length || now.off;
        // One thing said at a time: what is being done, then what the one being looked at needs, then what the edit has
        const failed = kind === 'enhanced' && now.stages.enhance && ['failed', 'skipped'].includes(now.stages.enhance.state) ? now.stages.enhance.message : '';
        text(el.note, use.busy() ? 'Playing comes back after the read.' : making ? stageSay('enhance', 'Enhancing') : cleaning ? stageSay('clean', 'Cleaning')
            : !el.enhance.hidden && !e.key ? `This needs a key from ${label(e.service)}. It goes under Sound cleaning in Settings.`
            : !el.enhance.hidden ? (failed ? failed + '. ' : '') + `The sound is sent over the internet to ${label(e.service)}, and usually takes a few minutes. It uses ${e.minutes} min of your credit.`
            : going('conform') ? stageSay('conform', 'Making the edit')
            : now.oldEdit ? `Your edit has the ${now.edit === now.used ? 'sound as it was cleaned before' : NAMES[now.edit].toLowerCase() + ' sound'}. Make the edit again to use this choice.`
            : now.own && now.used === 'clean' ? `Cleaned at ${WAYS[now.level].toLowerCase()}, for this session only. The original always stays.`
            : now.kept ? 'Your choice is kept. The original always stays.' : 'Nothing to decide if this sounds right: the edit uses the one with the tick.');
        drawTime();
        if (use.drawn) use.drawn(el.play);
    }
    // ---- Comparing the strengths. Every sample plays at once and one is let through: a change is heard where it has got to
    function cmpHush() {
        if (!cmp) return;
        cmp.playing = false;
        cmp.sources.forEach(s => { try { s.stop(); } catch (e) { /* not begun */ } s.disconnect(); });
        cmp.sources = []; cmp.through = {};
        OneSound.end('compare');
    }
    function cmpPlay() {
        cmpHush();
        const c = cmp, start = c.audio.currentTime + 0.05;
        c.audio.resume();
        Object.keys(c.sounds).forEach(k => {
            const s = c.audio.createBufferSource(), g = c.audio.createGain();
            s.buffer = c.sounds[k]; s.loop = true;
            g.gain.value = k === c.way ? 1 : 0;
            s.connect(g); g.connect(c.audio.destination);
            s.start(start);
            c.sources.push(s); c.through[k] = g;
        });
        c.playing = true;
        OneSound.begin('compare', () => { cmpHush(); cmpDraw(); });
    }
    function cmpWay(k) {
        cmp.way = k;
        const at = cmp.audio.currentTime;
        Object.keys(cmp.through).forEach(n => cmp.through[n].gain.setTargetAtTime(n === k ? 1 : 0, at, 0.008));      // no click
        cmpDraw();
    }
    const cmpReady = () => !!cmp && cmp.state === 'ready' && !!cmp.sounds[cmp.way];
    function cmpDraw() {
        const c = cmp, p = part(), ready = cmpReady(), e = c.credit;
        const secs = Math.round(c.seconds || now.sampleSeconds), most = p ? Math.max(0, Math.floor(p.seconds - now.sampleSeconds)) : 0;
        text(el['cmp-name'], c.state === 'ready' ? WAYS[c.way] : c.state === 'failed' ? 'Not made' : c.state === 'waiting' ? 'Waiting' : 'Making the samples');
        text(el['cmp-say'], c.state === 'ready' ? (c.way === 'raw' ? SAYS.raw : c.way === 'enhanced' ? SAYS.enhanced : now.levels[c.way])
            : c.state === 'failed' ? c.message : c.message ? c.message + '.' : 'About a minute. Nothing in the session is changed.');
        el['cmp-making'].hidden = c.state === 'ready' || c.state === 'failed';
        el['cmp-bar'].value = c.progress || 0;
        Object.keys(WAYS).forEach(k => {
            const b = el['cmp-' + k];
            b.hidden = k === 'enhanced' && !(c.have || []).includes(k);
            b.disabled = !c.sounds[k];
            b.classList.toggle('on', c.state === 'ready' && k === c.way);
            b.setAttribute('aria-pressed', String(k === c.way));
        });
        el['cmp-play'].disabled = !ready || !!use.busy();
        text(el['cmp-play'], c.playing ? 'Pause' : 'Play');
        el['cmp-use'].disabled = !ready || sending;
        el['cmp-from'].hidden = !p || most < 1 || c.state === 'failed';
        el['cmp-move'].max = String(most);
        if (c.at !== null && c.want === null && el['cmp-move'].value !== String(Math.round(c.at))) el['cmp-move'].value = String(Math.round(c.at));
        text(el['cmp-at'], c.at === null && c.want === null ? '' : 'From ' + clock(c.want === null ? c.at : c.want));
        el['cmp-here'].hidden = c.want === null;
        text(el['cmp-note'], c.state === 'ready' ? `${secs} seconds, over and over. All are equally loud, so you hear the cleaning and not the volume.` : '');
        el['cmp-all'].hidden = !now.levels[c.way] || c.state !== 'ready';
        el['cmp-all'].disabled = sending || now.all === c.way;
        text(el['cmp-all'], now.all === c.way ? `New sessions use ${WAYS[c.way].toLowerCase()}` : 'Use for all new sessions');
        // The one that costs: what it uses and what is left are said before the button, and the button says it again
        const s = now.stages.enhance || {}, making = going('enhance'), failed = ['failed', 'skipped'].includes(s.state) ? s.message + '. ' : '';
        el['cmp-ai'].hidden = c.state !== 'ready' || (c.have || []).includes('enhanced');
        text(el['cmp-ai-say'], making ? stageSay('enhance', 'Enhancing') + ' It joins the others when it is back.'
            : !e ? 'Checking your credit.'
            : !e.key ? `AI Enhance needs a key from ${label(now.enhance.service)}, added under Sound cleaning in Settings.`
            : failed + `AI Enhance sends the whole session to ${label(now.enhance.service)} online and uses about ${e.needs} min of credit. `
                + (e.left === null ? "Couldn't check your credit" + (e.problem ? ': ' + e.problem : '') + (/[.?!]$/.test(e.problem) ? '' : '.') : `You have ${e.left} min left.` + (e.enough ? '' : ' That is not enough, so nothing will be sent.')));
        el['cmp-send'].hidden = making || !e;
        el['cmp-send'].disabled = sending || !e || (e.key && (e.left === null || !e.enough));
        text(el['cmp-send'], !e || e.key ? `Try AI Enhance: uses ${e ? e.needs : ''} min of credit` : 'Set up AI Enhance');
        if (use.drawn) use.drawn(ready ? el['cmp-play'] : el['cmp-back']);
    }
    async function cmpAsk(body) {
        const r = await fetch('/sound-samples', body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : { cache: 'no-store' });
        const d = await r.json();
        if (d.error) throw new Error(d.error);
        return d;
    }
    async function cmpTake(c, d) {
        if (cmp !== c) return;
        if (d.state === 'none' || (c.id && d.id !== c.id)) { cmpEnd(false); use.toast('The comparing was ended on another screen', 'info'); return; }
        Object.assign(c, { id: d.id, message: d.message, progress: d.progress, at: d.at, seconds: d.seconds, have: d.have });
        const missing = d.have.filter(k => !c.sounds[k]);
        if (d.state === 'ready' && missing.length) {
            const got = await Promise.all(missing.map(async k => {
                const r = await fetch(`/sound-samples/${d.id}/${k}`);
                if (!r.ok) throw new Error('Could not fetch the samples');
                return [k, await c.audio.decodeAudioData(await r.arrayBuffer())];
            }));
            if (cmp !== c || c.id !== d.id) return;
            const playing = c.playing, first = !Object.keys(c.sounds).length;
            got.forEach(([k, b]) => { c.sounds[k] = b; });
            if (first) c.way = c.sounds[now.last] ? now.last : 'standard';
            if (playing) cmpPlay();
        }
        c.state = d.state;
        cmpDraw();
    }
    function cmpLook(c) {
        clearTimeout(c.timer);
        c.timer = setTimeout(async () => {
            if (cmp !== c) return;
            try { await cmpTake(c, await cmpAsk()); } catch (e) { if (cmp === c) { c.message = e.message === 'Failed to fetch' ? 'Could not reach the prompter' : e.message; cmpDraw(); } }
            if (cmp === c && c.state !== 'ready' && c.state !== 'failed') cmpLook(c);
        }, 700);
    }
    async function cmpStart(at) {
        hush();
        const c = cmp || { audio: new (window.AudioContext || window.webkitAudioContext)(), credit: null, way: 'standard' };
        if (cmp) { cmpHush(); clearTimeout(c.timer); }
        Object.assign(c, { id: 0, state: 'making', message: '', progress: 0, at, want: null, have: [], sounds: {}, sources: [], through: {}, playing: false });
        const first = !cmp;
        cmp = c;
        draw();
        if (first) { el['cmp-back'].focus({ preventScroll: true }); cmpCredit(c); }
        try { await cmpTake(c, await cmpAsk({ do: 'start', stamp, run: part() ? part().n : 0, at })); }
        catch (e) { if (cmp === c) { cmpEnd(false); use.toast(e.message === 'Failed to fetch' ? 'Could not reach the prompter' : e.message, 'error'); } return; }
        cmpLook(c);
    }
    async function cmpCredit(c) {
        let d;
        try { d = await (await fetch('/recording-sound/' + encodeURIComponent(stamp) + '/credit', { cache: 'no-store' })).json(); } catch (e) { d = null; }
        if (cmp !== c) return;
        c.credit = d && !d.error ? d : { key: now.enhance.key, needs: now.enhance.minutes, left: null, problem: '' };
        cmpDraw();
    }
    function cmpEnd(tell = true) {
        const c = cmp;
        if (!c) return;
        cmpHush();
        clearTimeout(c.timer);
        c.audio.close();
        cmp = null;
        if (tell) cmpAsk({ do: 'stop', id: c.id || undefined }).catch(() => { /* the prompter throws them away by itself later */ });
        if (stamp) { draw(); el.compare.focus({ preventScroll: true }); }
    }
    const label = s => s ? s.charAt(0).toUpperCase() + s.slice(1) : 'the service';
    async function get(body) {
        const mine = stamp;
        const r = await fetch('/recording-sound/' + encodeURIComponent(mine), body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : { cache: 'no-store' });
        const d = await r.json();
        if (d.error) throw new Error(d.error);
        if (stamp !== mine) return null;
        now = d;
        if (run >= d.runs.length) run = 0;
        return d;
    }
    async function post(body) {
        if (sending) return false;
        let ok = true;
        sending = true; draw();
        try { await get(body); } catch (e) { use.toast(e.message === 'Failed to fetch' ? 'Could not reach the prompter' : e.message, 'error'); ok = false; }
        sending = false; draw();
        return ok;
    }
    function choose(k) {
        if (k === kind) return;
        const go = playing() || !!coming && !!audio && !audio.paused;
        kind = k; armed = 0;
        if (has(k)) load(go); else hush();
        draw();
    }
    function turn(by) {
        const go = playing();
        run += by; spot = lead();
        hush();
        if (go && has(kind)) load(true);
        draw();
        // The button just pressed may be spent: the highlight goes to its neighbour
        if (document.activeElement === document.body) (el.next.disabled ? el.prev : el.next).focus();
    }
    KINDS.forEach(k => el[k].addEventListener('click', () => choose(k)));
    el.play.addEventListener('click', () => {
        if (use.busy()) return;
        if (playing()) { audio.pause(); if (coming) { coming.pause(); coming = null; } draw(); }
        else if (audio) audio.play().then(draw).catch(() => use.toast('Could not play it', 'error'));
        else if (!coming) load(true);
    });
    el.at.addEventListener('input', () => {
        spot = Math.min(Number(el.at.value), part() ? part().seconds : 0);
        if (audio) audio.currentTime = spot;
        drawTime();
    });
    el.prev.addEventListener('click', () => turn(-1));
    el.next.addEventListener('click', () => turn(1));
    el.keep.addEventListener('click', () => post({ do: 'keep', kind }));
    el.compare.addEventListener('click', () => cmpStart(null));
    el.redo.addEventListener('click', () => post({ do: 'edit' }));
    Object.keys(WAYS).forEach(k => el['cmp-' + k].addEventListener('click', () => cmpWay(k)));
    el['cmp-play'].addEventListener('click', () => { if (cmp.playing) cmpHush(); else if (cmpReady() && !use.busy()) cmpPlay(); cmpDraw(); });
    el['cmp-move'].addEventListener('input', () => { cmp.want = Number(el['cmp-move'].value); cmpDraw(); });
    el['cmp-here'].addEventListener('click', () => cmpStart(cmp.want));
    el['cmp-back'].addEventListener('click', () => cmpEnd());
    el['cmp-use'].addEventListener('click', async () => {
        const way = cmp.way;
        if (!await post({ do: 'use', kind: way })) return;
        kind = way === 'raw' || way === 'enhanced' ? way : 'clean';
        cmpEnd();
    });
    el['cmp-all'].addEventListener('click', async () => {
        const way = cmp.way;
        sending = true; draw();
        try {
            const d = await (await fetch('/cleaning', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ noise_level: way }) })).json();
            if (d.error) throw new Error(d.error);
            now.all = d.settings.noise_level;
        } catch (e) { use.toast(e.message === 'Failed to fetch' ? 'Could not reach the prompter' : e.message, 'error'); }
        sending = false; draw();
    });
    el['cmp-send'].addEventListener('click', () => {
        if (!cmp.credit.key) { api.close(); use.adjust(); return; }
        post({ do: 'enhance' });
    });
    el.again.addEventListener('click', () => post({ do: 'again' }));
    el.adjust.addEventListener('click', () => { api.close(); use.adjust(); });
    el.enhance.addEventListener('click', () => {
        if (!now.enhance.key) { api.close(); use.adjust(); return; }
        if (!armed) { armed = 1; draw(); setTimeout(() => { if (armed) { armed = 0; draw(); } }, 6000); return; }     // it leaves the building, and costs: asked twice
        armed = 0;
        post({ do: 'enhance' });
    });
    el.close.addEventListener('click', () => api.close());
    box.addEventListener('click', e => { if (e.target === box) api.close(); });
    window.addEventListener('resize', () => { if (stamp) drawTime(); });
    // Before the page's own keys: Escape closes this and nothing behind it
    window.addEventListener('keydown', e => { if (stamp && e.key === 'Escape') { e.preventDefault(); e.stopImmediatePropagation(); api.back(); } else if (stamp && use.own) e.stopPropagation(); }, true);
    const api = {
        isOpen: () => stamp !== null,
        async open(which) {
            hush();
            stamp = which; now = null; run = 0; spot = 0; armed = 0; asked = Date.now();
            try { if (!await get()) return; } catch (e) { stamp = null; use.toast(e.message === 'Failed to fetch' ? 'Could not reach the prompter' : e.message, 'error'); return; }
            kind = now.runs.some(r => r.have[now.used]) ? now.used : 'raw';
            spot = lead();
            box.hidden = false;
            draw();
            el.play.focus({ preventScroll: true });
        },
        close() {
            if (stamp === null) return;
            hush();
            clearTimeout(timer); timer = null;
            stamp = null;
            cmpEnd(); now = null; box.hidden = true;
            use.closed();
        },
        // One step: out of the comparing, or closed
        back() { if (cmp) cmpEnd(); else api.close(); },
        fresh() {
            if (stamp === null) return;
            if (use.busy()) { api.close(); return; }                                // a read began: nothing plays over it
            if (timer) return;
            timer = setTimeout(async () => {                                        // a few times a second while something is made: once every 2 s will do
                timer = null; asked = Date.now();
                try { if (stamp !== null && await get()) { draw(); const c = cmp; if (c && c.state === 'ready') await cmpTake(c, await cmpAsk()); } } catch (e) { /* the next one will */ }
            }, Math.max(0, 2000 - (Date.now() - asked)));
        },
    };
    return api;
}
