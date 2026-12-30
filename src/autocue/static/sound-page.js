/*
 * The Sound page: the microphone, the headphones and a test of both. One page, drawn by the prompter and by the remote.
 *
 * SoundPage(root, { pre, toast(text, level), ask(label, value, save), play(kind), extra, showing() })
 *   open()/close()   the page is on the screen, or gone. Nothing is asked of the prompter while it is closed
 *   state(d)         a `sound_page` message; check(d): a `soundcheck` one; refresh(): something was plugged in or out
 *
 * Everything is drawn once and only changed in place, so the controller's highlight stays where it is, and the live
 * level is one bar moved by the graphics chip.
 */
'use strict';
function SoundPage(root, use) {
    const LOW = -60;                                    // decibels at the left end of the level
    const at = db => Math.max(0, Math.min(1, (db - LOW) / -LOW));
    const CLEAN = {
        auto: ['After each session', 'Room noise is taken out and the loudness evened, by itself. The sound as it was recorded is always kept too.'],
        manual: ['When I ask', 'Nothing happens until you press Clean on a session. The sound as it was recorded is always kept too.'],
        off: ['Never', 'You get the sound exactly as it was recorded.'],
    };
    const TEST_WHY = 'About 20 seconds. Worth doing in a new place: it finds a noisy fan or a quiet mic before you record a whole read.';
    let now = null, test = null, shown = false, timer = null, tick = null, picking = '', busy = false, mine = false, stayed = 0, asked = 0;
    const el = {}, id = name => use.pre + '-' + name;
    const btn = (name, text, more = '') => `<button type="button" class="${use.button}${more}" id="${id(name)}">${text}</button>`;
    const turn = (what, title) => `<span class="sp-turn"><span class="sp-lbl">${title}</span>${btn(what + '-down', '&minus;')}<b id="${id(what)}"></b>${btn(what + '-up', '+')}</span>`;
    root.classList.add('sp');
    root.innerHTML = `
        <section class="sp-card" id="${id('mic-card')}">
            <h3>Listening with</h3>
            <div class="sp-head"><b class="sp-name" id="${id('mic')}"></b><span class="sp-chip" id="${id('mic-state')}"></span></div>
            <div class="sp-body" id="${id('mic-body')}">
                <div class="sp-meter"><i class="sp-good"></i><i class="sp-bar" id="${id('bar')}"></i></div>
                <div class="sp-scale"><span>Quiet</span><span class="sp-good-word">Good</span><span>Loud</span></div>
                <div class="sp-say" id="${id('mic-say')}"></div>
                <div class="sp-row">${turn('input', 'Input level')}${btn('mic-change', 'Change')}${btn('mic-name', 'Rename')}</div>
            </div>
            <div class="sp-list" id="${id('mic-list')}" hidden></div>
        </section>
        <section class="sp-card" id="${id('out-card')}">
            <h3>Headphones</h3>
            <div class="sp-head"><b class="sp-name" id="${id('out')}"></b></div>
            <div class="sp-body" id="${id('out-body')}">
                <div class="sp-say" id="${id('out-say')}"></div>
                <div class="sp-row">${turn('volume', 'Volume')}${btn('mute', 'Mute')}</div>
                <div class="sp-row">${btn('chime', 'Test sound')}${btn('hear', 'Hear yourself')}${btn('out-back', 'Reconnect', ' go')}${btn('out-change', 'Change or connect')}</div>
                <div class="sp-note" id="${id('hear-say')}"></div>
            </div>
            <div class="sp-list" id="${id('out-list')}" hidden></div>
        </section>
        <section class="sp-card sp-test" id="${id('test-card')}">
            <h3>Test my sound</h3>
            <div class="sp-step" id="${id('step')}"></div>
            <div class="sp-line" id="${id('line')}"></div>
            <div class="sp-say" id="${id('do')}"></div>
            <div class="sp-row">
                ${btn('start', 'Test my sound', ' go')}${btn('done', 'Done', ' go')}${btn('cancel', 'Cancel')}
                ${btn('raw', '&#9654; Before')}${btn('clean', '&#9654; After')}${btn('enh', '&#9654; Enhanced')}
                ${btn('again', 'Clean it again')}${btn('keep', 'Save as a profile')}${btn('roomonly', 'Only the quiet room')}
            </div>
            <div class="sp-note" id="${id('room')}"></div>
        </section>
        <section class="sp-card">
            <h3>Final sound from</h3>
            <div class="sp-head"><b class="sp-name">Same as listening</b></div>
            <div class="sp-note" id="${id('final')}"></div>
            <h3>Clean the sound</h3>
            <div class="sp-row">${Object.keys(CLEAN).map(k => btn('clean-' + k, CLEAN[k][0])).join('')}</div>
            <div class="sp-note" id="${id('clean-say')}"></div>
        </section>`;
    root.querySelectorAll('[id]').forEach(e => { el[e.id.slice(use.pre.length + 1)] = e; });
    const good = root.querySelector('.sp-good');

    async function post(what, to) {
        try {
            const r = await fetch('/sound-page', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ do: what, to }) });
            const d = await r.json();
            if (d.error) { if (what !== 'stay') use.toast(d.error, 'error'); return null; }
            draw(d);
            return d;
        } catch (e) { if (what !== 'stay') use.toast('Could not reach the prompter', 'error'); return null; }
    }
    async function refresh() {
        asked = Date.now();
        try { draw(await (await fetch('/sound-page')).json()); } catch (e) { /* asked again at the next change */ }
    }
    const text = (name, said, bad) => { if (el[name].textContent !== said) el[name].textContent = said; el[name].classList.toggle('bad', !!bad); };

    // ---------------------------------------------------------------- as it stands
    function draw(d) {
        if (d) now = d;
        if (!now) return;
        const m = now.mic, o = now.out, locked = !!now.locked;
        text('mic', m.name);
        el.mic.classList.toggle('long', (m.name || '').length > 25);
        el.mic.title = m.name;
        if (!m.plugged) heard({ state: now.mics.length || m.chosen ? 'Not plugged in' : 'None found', say: now.mics.length
            ? 'Plug it in, or press Change to use another. Nothing is changed for you.' : 'Plug a microphone into the prompter.' }, true);
        good.style.left = at(m.good[0]) * 100 + '%';
        good.style.width = (at(m.good[1]) - at(m.good[0])) * 100 + '%';
        // The level inside the adapter where it has one; the prompter's own trim, in decibels, where it has not
        text('input', !m.plugged ? '\u2013' : m.input !== null ? m.input + '%' : (m.gain > 0 ? '+' : '') + m.gain + ' dB');
        ['input-down', 'input-up'].forEach(n => { el[n].disabled = locked || !m.plugged; });
        el['mic-change'].disabled = locked && m.plugged;
        el['mic-name'].hidden = !m.chosen;
        text('out', o.name);
        el.out.title = o.name;
        el.out.classList.toggle('long', o.name.length > 24);
        // A headset that dropped out is said, with one press to have it back
        const away = o.away, wrong = (now.trouble || {}).say;
        text('out-say', now.doing ? now.doing + '…' : wrong || (away && away.dropped ? `${away.name} dropped out` : [o.state, o.note].filter(Boolean).join('. ')),
            !now.doing && (!!wrong || !!away || !o.ok));
        el['out-back'].hidden = !away;
        el['hear-say'].hidden = !!away;         // nothing to hear through: room for the way back
        el['out-back'].textContent = wrong ? 'Try again' : away && away.dropped ? 'Reconnect' : 'Connect';
        const has = o.level !== null;
        el['volume-down'].parentElement.hidden = !has;
        text('volume', has ? o.level + '%' : '');
        el.mute.hidden = o.muted === null;
        el.mute.textContent = o.muted ? 'Unmute' : 'Mute';
        el.mute.classList.toggle('on', !!o.muted);
        const quiet = !!now.reading;
        el.chime.disabled = !o.ok || quiet;
        el.hear.disabled = !now.hearing && (!o.ok || o.kind === 'screen' || o.kind === 'speaker');
        el.hear.textContent = now.hearing ? 'Stop hearing' : 'Hear yourself';
        el.hear.classList.toggle('on', now.hearing);
        text('hear-say', now.hearProblem && now.hearing ? now.hearProblem : now.hearing ? 'On, about half a second late. It goes off when you leave this page.'
            : 'Hear yourself: headphones only, or it howls.', now.hearProblem && now.hearing);
        text('final', 'The sound is recorded with the microphone above.');
        const way = CLEAN[now.cleaning.processing] ? now.cleaning.processing : 'auto';
        Object.keys(CLEAN).forEach(k => el['clean-' + k].classList.toggle('on', k === way));
        text('clean-say', CLEAN[way][1]);
        if (locked) text('mic-say', now.locked);
        lists();
        drawTest();
    }
    function lists() {
        ['mic', 'out'].forEach(which => {
            const open = picking === which, list = el[which + '-list'];
            if (which === 'mic' && picking === 'name') return;      // being typed
            el[which + '-body'].hidden = open;
            list.hidden = !open;
            if (!open) { list.innerHTML = ''; return; }
            if (which === 'out') return outList(list);
            const all = now.mics.map(m => [m.index, m.name, m.on, true]);
            const key = JSON.stringify(all);
            if (list.dataset.key === key && list.children.length) return;
            list.dataset.key = key;
            list.innerHTML = '';
            all.forEach(([to, name, on, ready], i) => {
                const b = document.createElement('button');
                b.type = 'button'; b.id = id(which + '-pick-' + i); b.className = use.button + (on ? ' on' : ''); b.textContent = name; b.disabled = !ready;
                b.addEventListener('click', async () => { picking = ''; lists(); land(which + '-change'); await post(which, to); });
                list.appendChild(b);
            });
            if (!all.length) { const n = document.createElement('div'); n.className = 'sp-say'; n.textContent = 'No microphone is plugged in'; list.appendChild(n); }
            const back = document.createElement('button');
            back.type = 'button'; back.id = id(which + '-pick-none'); back.className = use.button; back.textContent = 'Leave it as it is';
            back.addEventListener('click', () => { picking = ''; lists(); land(which + '-change'); });
            list.appendChild(back);
        });
    }
    // What can be listened through, the headsets that could be, and a new one: a press connects it and listens through it
    function outList(list) {
        const wrong = now.trouble || {}, found = now.found || [], bt = now.bluetooth, key = JSON.stringify([now.outs, now.doing, wrong, now.found, now.reading, bt]);
        if (list.dataset.key === key && list.children.length) return;
        const held = list.contains(document.activeElement) ? document.activeElement.id : '';
        list.dataset.key = key;
        list.innerHTML = '';
        const say = (said, bad) => { const n = document.createElement('div'); n.className = 'sp-say' + (bad ? ' bad' : ''); n.textContent = said; list.appendChild(n); };
        const add = (name, said, act, more = '', off = false) => {
            const b = document.createElement('button');
            b.type = 'button'; b.id = id('out-' + name); b.className = use.button + more; b.textContent = said; b.disabled = off;
            b.addEventListener('click', act); list.appendChild(b);
        };
        const shut = () => { picking = ''; lists(); land('out-change'); };
        if (now.doing) say(now.doing + '…');
        else if (wrong.say) { say(wrong.say, true); add('retry', 'Try again', () => headset(wrong.what, wrong.address), ' go'); }
        // What was just found, then the headsets to connect, then what is there already: on the glass only the first few show at once
        found.forEach((f, i) => add('found-' + i, 'Pair ' + f.name, () => headset('pair', f.address), ' go', !!now.doing || now.reading));
        now.outs.map((o, i) => [o, i]).sort((a, b) => a[0].ready - b[0].ready).forEach(([o, i]) => {
            const address = o.id.startsWith('bt:') ? o.id.slice(3) : '';
            if (o.ready) add('pick-' + i, o.name + (address ? ' (connected)' : ''), async () => { shut(); await post('out', o.id); }, o.on ? ' on' : '');
            else if (address) add('pick-' + i, 'Connect ' + o.name, () => headset('connect', address), '', !!now.doing);
        });
        if (!now.outs.length) say('Nothing to listen through was found');
        if (bt) {
            if (now.reading) say('A new headset can be paired when you have stopped reading.');
            else {
                if (!now.doing && !found.length) say('New headset: hold its button until its light flashes, then press Pair.');
                add('find', found.length || wrong.what === 'find' ? 'Look again' : 'Pair a new headset', () => headset('find'), '', !!now.doing);
            }
        }
        add('pick-none', 'Leave it as it is', () => { shut(); post('leave'); });
        list.scrollTop = 0;
        if (held) land(list.querySelector('#' + CSS.escape(held) + ':not(:disabled)') ? held.slice(use.pre.length + 1) : found.length ? 'out-found-0' : wrong.say ? 'out-retry' : 'out-pick-none');
    }
    // Connecting, looking and pairing take a while: said at once, and the list stays open until it has worked
    async function headset(what, address) {
        if (now.doing) return;
        now.doing = { connect: 'Connecting', find: 'Looking for headsets, about 8 seconds', pair: 'Pairing, up to a minute' }[what];
        now.trouble = {};
        draw();
        const d = await post(what, address);
        if (!d) { await refresh(); return; }
        if (picking !== 'out') return;
        if (d.trouble.say) land('out-retry');
        else if (what === 'find') land('out-found-0');
        else { picking = ''; lists(); land('out-change'); }
    }
    // Its name typed on the page itself, on a phone or computer
    function naming() {
        picking = 'name';
        const list = el['mic-list'];
        list.innerHTML = '';
        list.dataset.key = '';
        const box = document.createElement('input'), row = document.createElement('div'), done = () => { picking = ''; lists(); };
        box.type = 'text'; box.maxLength = 40; box.value = (now.mics.find(m => m.on) || {}).own || ''; box.placeholder = 'Your name for it, e.g. Desk mic';
        row.className = 'sp-row';
        [['Save', async () => { const name = box.value; done(); await post('name', name); }], ['Cancel', done]].forEach(([said, act]) => {
            const b = document.createElement('button');
            b.type = 'button'; b.className = use.button; b.textContent = said; b.addEventListener('click', act); row.appendChild(b);
        });
        box.addEventListener('keydown', e => { if (e.key === 'Enter') row.firstChild.click(); });
        list.append(box, row);
        list.hidden = false; el['mic-body'].hidden = true;
        box.focus();
    }
    const land = name => { if (use.focus) use.focus(el[name] || document.getElementById(id(name))); };

    // ---------------------------------------------------------------- the live level
    let drop = 0;
    const COLOUR = { 'Working': 'ok', 'Listening': 'ok', 'Too quiet': 'warn', 'Waiting for a mic': 'warn', 'Level at zero': 'warn', 'Muted': 'warn', 'Too loud': 'bad', 'No sound': 'bad', 'Not plugged in': 'bad', 'None found': 'bad' };
    let chip = null;
    function heard(l, gone) {
        if (chip !== l.state) {         // written only when it changes: ten times a second is for the bar alone
            chip = l.state;
            el['mic-state'].textContent = l.state || 'Opening';
            el['mic-state'].className = 'sp-chip ' + (COLOUR[l.state] || '');
        }
        if (gone || !(now && now.locked)) text('mic-say', l.say || '\u00a0', gone);
        if (gone) { drop = 0; el.bar.style.transform = 'scaleX(0)'; }
    }
    async function level() {
        if (busy || !shown || !use.showing()) return;
        busy = true;
        try {
            const l = await (await fetch('/level')).json();
            const here = !now || now.mic.plugged;
            if (l.missing || !here) {
                if (Date.now() - asked > 3000) refresh();       // it may have come back, or just gone
                if (l.missing && here && now) heard({ state: 'No sound', say: 'The microphone could not be opened. Unplug it and plug it in again.' }, true);
            } else {
                // Up at once, down gently, so a syllable can be seen
                drop = Math.max(at(l.now === null || l.now === undefined ? -100 : l.now), drop - 0.04);
                el.bar.style.transform = `scaleX(${drop.toFixed(3)})`;
                heard(l);
            }
            if (now && now.hearing && mine && Date.now() - stayed > 2500) { stayed = Date.now(); post('stay'); }
        } catch (e) { /* the next one */ }
        busy = false;
    }

    // ---------------------------------------------------------------- the test
    const going = () => !!test && (test.phase === 'room' || test.phase === 'line');
    function drawTest() {
        const c = test || { phase: 'idle', result: {}, have: {} }, r = c.result || {}, have = c.have || {}, v = c.verdict;
        const cleaning = c.phase === 'cleaning', done = !c.onlyRoom && have.raw && !going();
        root.classList.toggle('testing', going());
        clearInterval(tick);
        const say = () => {
            const left = Math.max(0, Math.ceil((c.left || 0) - (Date.now() - c.at) / 1000));
            text('step', c.phase === 'room' ? 'Stay quiet for ' + left + ' seconds' : 'Now read this out loud, as you would in a read');
            text('do', c.phase === 'room' ? 'This records the sound of the room on its own.' : 'Press Done when you have read it.');
        };
        if (going()) { say(); tick = setInterval(say, 250); }
        else if (c.problem) { text('step', c.problem, true); text('do', ''); }
        else if (c.onlyRoom && c.phase === 'done') { text('step', 'The quiet room is recorded'); text('do', ''); }
        else if (done && v) { text('step', v.say, !v.good); text('do', v.do + (v.gain && now && now.mic.input === null ? ` (about ${v.gain} dB)` : '')); }
        else { text('step', cleaning ? 'Cleaning it, a few seconds' : 'Find out how you sound'); text('do', cleaning ? '' : TEST_WHY); }
        el.step.classList.toggle('good', !!(done && v && v.good && !c.problem));
        text('line', c.phase === 'line' && c.line ? '\u201C' + c.line + '\u201D' : '');
        const off = !!(now && (now.reading || !now.mic.plugged));
        el.start.hidden = going() || cleaning;
        el.start.disabled = el.roomonly.disabled = off;
        el.start.textContent = done || c.problem ? 'Test again' : 'Test my sound';
        el.start.classList.toggle('go', !(done && v && v.good));
        el.done.hidden = c.phase !== 'line';
        el.cancel.hidden = !going();
        el.raw.hidden = !done;
        el.clean.hidden = !(done && have.clean);
        el.enh.hidden = !(done && have.enhanced);
        el.again.hidden = el.keep.hidden = !use.extra || !done || cleaning;
        el.roomonly.hidden = going() || cleaning || done;
        const room = c.room;
        text('room', going() ? '' : room ? 'Quiet room recorded at ' + new Date(room.made * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })
            + (room.fresh ? ', for laying under cuts.' : '. Over 12 hours old, so not used.')
            : 'It also records the quiet room, for laying under cuts.');
    }
    async function ask(what) {
        try {
            const d = await (await fetch('/soundcheck/' + what, { method: 'POST' })).json();
            if (d.error) use.toast(d.error, 'error'); else check(d);
        } catch (e) { use.toast('Could not reach the prompter', 'error'); }
    }
    function check(d) {
        const was = test && test.phase;
        if (d) test = { ...d, at: Date.now() };
        drawTest();
        if (d && shown && was !== test.phase) refresh();        // what a test locks, and gives back
        // The highlight goes on to what comes next, so a test is A, read, A
        if (d && shown && was !== test.phase) land(test.phase === 'room' ? 'cancel' : test.phase === 'line' ? 'done' : test.phase === 'done' && !test.onlyRoom ? 'raw' : 'start');
    }

    // ---------------------------------------------------------------- the buttons
    const on = (name, act) => el[name].addEventListener('click', act);
    const step = way => {
        const m = now.mic;
        if (m.input !== null) { m.input = Math.max(0, Math.min(100, m.input + way * 5)); text('input', m.input + '%'); post('input', m.input); }
        else { m.gain = Math.max(-24, Math.min(24, m.gain + way * 2)); post('gain', m.gain); }
    };
    const louder = way => {
        const o = now.out;
        o.level = Math.max(0, Math.min(100, o.level + way * 5));
        text('volume', o.level + '%');
        post('volume', o.level);
    };
    on('input-down', () => step(-1)); on('input-up', () => step(1));
    on('volume-down', () => louder(-1)); on('volume-up', () => louder(1));
    on('mic-change', () => { picking = 'mic'; lists(); land('mic-pick-0'); });
    on('out-change', () => { picking = 'out'; lists(); const first = el['out-list'].querySelector('button:not(:disabled)'); if (first) land(first.id.slice(use.pre.length + 1)); });
    on('out-back', () => { if (now.out.away) headset('connect', now.out.away.address); });
    on('mic-name', () => !use.ask ? naming() : use.ask('Your name for this microphone (leave it empty for its own)', (now.mics.find(m => m.on) || {}).own || '', name => post('name', name)));
    on('mute', () => post('mute', !now.out.muted));
    on('chime', () => post('chime'));
    on('hear', async () => { mine = !now.hearing; stayed = Date.now(); await post('hear', mine); });
    on('start', () => ask('start')); on('done', () => ask('done')); on('cancel', () => ask('cancel'));
    on('roomonly', () => ask('room')); on('again', () => ask('clean')); on('keep', () => use.extra && use.extra());
    on('raw', () => use.play('raw')); on('clean', () => use.play('clean')); on('enh', () => use.play('enhanced'));
    Object.keys(CLEAN).forEach(k => on('clean-' + k, async () => {
        try {
            const d = await (await fetch('/cleaning', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ processing: k }) })).json();
            if (d.error) use.toast(d.error, 'error'); else refresh();
        } catch (e) { use.toast('Could not reach the prompter', 'error'); }
    }));

    return {
        open() {
            if (shown) return;
            shown = true; picking = ''; drop = 0;
            refresh();
            clearInterval(timer);
            timer = setInterval(level, 100);
        },
        close() {
            if (!shown) return;
            shown = false;
            clearInterval(timer);
            if (mine && now && now.hearing) post('hear', false);
            mine = false;
        },
        // B on the controller: a list that is open closes first, and a test under way stops
        back() {
            if (going()) { ask('cancel'); return true; }
            if (!picking) return false;
            const was = picking;
            picking = ''; lists(); land(was + '-change');
            return true;
        },
        state(d) { if (shown) draw(d); else if (d) now = d; },
        refresh() { if (shown) refresh(); },
        check, going,
    };
}
