/*
 * The Cameras page: what each camera sees and has left, and a test of all of them. One page, drawn by the prompter and by the remote.
 *
 * CamerasPage(root, { pre, button, toast(text, level), mode(to), view(), leave(), focus(el), mic(), sound(), place(where) })
 *   view() opens Multicam: only given where nothing else on the screen does
 *   mic() is { say, dot } for the microphone, and sound() opens its page: with them this is Microphone and cameras.
 *   place(where) puts the Sound page there while the cameras are off, or back in its own place with null
 *   open()/close()   the page is on the screen, or gone. Nothing is asked of the prompter while it is closed
 *   state(d)         a `cameras_page` message; back(): out of the test, true if there was something to come out of
 *
 * The pictures are stills, a new one every three seconds, and none at all while anything is read or recorded.
 * What is drawn is only changed where it differs, so the controller's highlight stays where it is.
 *
 * camerasStrip(d, heard) is the thin strip: how each camera stands, and the microphone, over the script on the glass.
 */
'use strict';
function camerasStrip(d, heard) {
    const esc = t => String(t == null ? '' : t).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    const one = (state, name, say) => `<span class="${state}"><i></i><b>${esc(name)}</b>${say ? `<em> ${esc(say)}</em>` : ''}</span>`;
    const cams = d.mode === 'audio' ? [] : d.cameras.map(c => !c.connected ? one('bad', c.name, 'not connected')
        // Whole hours will do here; the card has the minutes
        : one(c.state, c.name, [c.battery != null ? c.battery + '%' : '', c.left ? c.left.replace(/( h) \d+ min$/, '$1') + ' left' : ''].filter(Boolean).join(', ')));
    return cams.length ? cams.join('') + (heard ? one(heard.state || '', 'Sound', heard.say) : '') : '';
}
function CamerasPage(root, use) {
    const EVERY = 3000, WORD = { good: 'Good', check: 'Check', wait: 'Waiting', bad: 'Look' };
    let now = null, shown = false, at = 'main', sure = 0, posting = false, looking = false, timer = null, tick = null, ends = 0, asked = 0;
    const id = name => use.pre + '-' + name, $ = name => document.getElementById(id(name));
    const esc = t => String(t == null ? '' : t).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    const btn = (name, text, more = '') => `<button type="button" class="${use.button}${more}" id="${id(name)}" data-do="${name}">${text}</button>`;
    root.classList.add('cp');
    const mic = use.mic ? `<div class="cp-mic"><span id="${id('mic-dot')}"></span><b>Microphone</b><span class="say" id="${id('mic-say')}"></span><span class="st-level" id="${id('level')}"><i></i></span>${btn('sound', 'Settings')}</div>` : '', slot = use.place ? `<div class="cp-sound" id="${id('sound-here')}" hidden></div>` : '';
    root.innerHTML = `<div class="cp-top"><div class="cp-title"><h2 id="${id('h')}"></h2><p id="${id('say')}"></p></div><div class="cp-btns" id="${id('btns')}"></div></div>
        <div class="cp-loud" id="${id('loud')}" role="alert" hidden></div>
        ${mic}${slot}<div class="cp-body" id="${id('body')}"></div><p class="cp-foot" id="${id('foot')}"></p>`;

    // Set only what has changed, and keep the highlight on a button that was drawn again
    function put(name, html) {
        const el = $(name);
        if (el._html === html) return;
        const on = el.contains(document.activeElement) ? document.activeElement.id : (el.querySelector('.pad-focus') || {}).id;
        el._html = html;
        el.innerHTML = html;
        if (on && use.focus) use.focus(document.getElementById(on) || root.querySelector('button:not([disabled])'));
    }
    async function post(what) {
        if (posting) return;
        posting = true;
        try {
            const r = await fetch('/cameras-page', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ do: what }) });
            const d = await r.json();
            if (d.error) use.toast(d.error, 'error'); else take(d);
        } catch (e) { use.toast('Could not reach the prompter', 'error'); }
        posting = false;
    }
    async function refresh() {
        asked = Date.now();
        try { take(await (await fetch('/cameras-page', { cache: 'no-store' })).json()); } catch (e) { /* asked again soon */ }
    }
    function take(d) {
        const was = now && now.test.busy;
        now = d;
        ends = d.test.phase === 'recording' ? Date.now() + d.test.left * 1000 : 0;
        if (was && !d.test.busy) sure = 0;
        if (shown) draw();
    }

    // ---------------------------------------------------------------- as it stands
    function micDraw() {
        const m = use.mic && use.mic(), say = m && $('mic-say');
        if (m && say.textContent !== m.say) say.textContent = say.title = m.say;
        if (m) $('mic-dot').className = m.dot;
    }
    // With the cameras off, the whole Sound page is here in place of the microphone's line and the pictures
    function soundHere(on) {
        if (!use.place) return;
        $('sound-here').hidden = !on;
        $('body').hidden = root.querySelector('.cp-mic').hidden = on;
        use.place(on ? $('sound-here') : null);
    }
    function draw() {
        if (!now) return;
        const t = now.test, loud = $('loud');
        // A camera that would not stop is said on every part of the page until it has
        const going = t.going.length ? `<b>${esc(t.going.join(' and '))} ${t.going.length === 1 ? 'is' : 'are'} still recording.</b> <span>Stop ${t.going.length === 1 ? 'it' : 'them'} here, or on the camera.</span>${btn('stop', 'Stop the cameras', ' red')}` : '';
        loud.hidden = !going;
        put('loud', going);
        if (at === 'test') drawTest(t); else drawMain(t);
    }
    function drawMain(t) {
        const audio = now.mode === 'audio';
        soundHere(audio);
        put('h', use.mic ? 'Microphone and cameras' : 'Cameras');
        put('say', esc(now.say));
        $('say').className = now.trouble;
        put('btns', '<span class="sb-seg">' + btn('video', 'Cameras and sound', audio ? '' : ' on') + btn('audio', 'Sound only', audio ? ' on' : '') + '</span>' +
            (use.view ? btn('view', 'Open Multicam') : '') + (use.leave ? btn('leave', '&#9664; Back') : ''));
        root.querySelectorAll('[data-do=video],[data-do=audio]').forEach(b => { b.disabled = now.busy || t.busy; });
        if (audio) {
            // Nothing about cameras that are off, but how to have them
            put('body', use.place ? '' : '<div class="cp-off">The cameras are off. Press Cameras and sound to use them.</div>');
            put('foot', '');
            return;
        }
        // Three or four cameras and one that won't stop: the warning needs the room, and there are no pictures then anyway
        const live = '<span class="cp-tag">Live</span>', bare = t.going.length > 0 && now.cameras.length > 2 && !!now.resting;
        const cards = now.cameras.map(c => `<div class="cp-card" data-cam="${esc(c.id)}"><div class="cp-pic"><canvas hidden></canvas><span class="cp-none">${
            c.connected ? esc(now.resting || 'Getting its picture') : 'No picture'}</span>${c.live ? live : ''}<span class="cp-old" hidden></span></div>
            <div class="cp-cap">${c.live && bare ? live : ''}<b>${esc(c.name)}</b><span class="${c.state}">${esc(c.say)}</span></div></div>`).join('');
        const many = now.cameras.length, n = many < 5 ? Math.max(2, many) : many < 7 ? 3 : many < 13 ? 4 : 6;
        put('body', (cards ? `<div class="cp-cams${bare ? ' bare' : ''}" style="--n:${n}">${cards}</div>` : '<div class="cp-cams none"></div>') +
            `<div class="cp-acts">${btn('test', 'Test my cameras')}<span>${esc(t.busy ? 'Testing now' : t.last ? 'Last test: ' + t.last : `Takes ${t.seconds} seconds`)}</span></div>`);
        put('foot', (now.off.length ? `Not used: ${esc(now.off.length > 1 ? now.off.slice(0, -1).join(', ') + ' and ' + now.off[now.off.length - 1] : now.off[0])}.` : ''));
    }
    function drawTest(t) {
        const busy = t.busy, done = t.phase === 'done';
        soundHere(false);
        put('h', 'Test my cameras');
        put('say', esc(t.say));
        $('say').className = '';
        put('btns', busy ? btn('stop-test', 'Stop', ' red') : (done && t.files ? btn('delete', sure > Date.now() ? 'Press again to delete' : 'Delete the test clips') : '') +
            btn('start', done ? 'Test again' : 'Start the test', ' go') + btn('back', '&#9664; Back'));
        const start = $('start');
        if (start) start.disabled = !!now.refused;
        const rows = t.rows.map(r => `<div class="cp-row"><span>${esc(r.name)}<small>${esc(r.say)}</small></span><b class="${r.state}">${WORD[r.state] || ''}</b></div>`).join('');
        const running = `<div class="cp-run"><b id="${id('count')}">${t.phase === 'recording' ? Math.ceil(t.left) : ''}</b><span>${
            t.phase === 'starting' ? 'Waiting for each camera to say that it is recording' : t.phase === 'stopping' ? 'Waiting for each camera to say that it has stopped' : 'seconds left. Talk while it records'}</span></div>`;
        put('body', busy ? running : `<div class="cp-box">${rows || `<div class="cp-row"><span>Nothing tested yet<small>Every camera records with your microphone. Then you see here whether each one recorded, stopped and has room left.</small></span></div>`}</div>`);
        put('foot', !busy && now.refused ? esc(now.refused) + '.'
            : 'A test makes a short clip on each card, and that clip stays there. Nothing from a test goes into a session or an edit.');
        clock();
    }
    function clock() {
        const el = ends && $('count');
        if (el) el.textContent = Math.max(0, Math.ceil((ends - Date.now()) / 1000));
    }

    // ---------------------------------------------------------------- the pictures
    async function look() {
        if (looking || !shown || at !== 'main' || !now || now.resting || document.hidden) return;
        looking = true;
        await Promise.all(now.cameras.filter(c => c.connected).map(async c => {
            const card = [...root.querySelectorAll('.cp-card')].find(e => e.dataset.cam === c.id);
            if (!card) return;
            const none = card.querySelector('.cp-none'), old = card.querySelector('.cp-old'), canvas = card.querySelector('canvas');
            try {
                const r = await fetch(`/cameras-page/picture/${encodeURIComponent(c.id)}.jpg`, { cache: 'no-store' });
                if (r.status !== 200) { canvas.hidden = true; none.hidden = false; none.textContent = r.status === 403 ? 'This device isn’t allowed to see pictures yet' : (now && now.resting) || 'No picture just now'; old.hidden = true; return; }
                const age = Number(r.headers.get('X-Frame-Age-Ms') || 0) / 1000, live = r.headers.get('X-Frame-Live') !== '0';
                const pic = await createImageBitmap(await r.blob());
                // Turned as multicam turns it, and no bigger than it is shown
                const side = c.turn % 180 !== 0, scale = Math.min(1, 800 / Math.max(pic.width, pic.height));
                const w = Math.round(pic.width * scale), h = Math.round(pic.height * scale);
                canvas.width = side ? h : w; canvas.height = side ? w : h;
                const g = canvas.getContext('2d');
                g.translate(canvas.width / 2, canvas.height / 2);
                g.rotate(c.turn * Math.PI / 180);
                g.drawImage(pic, -w / 2, -h / 2, w, h);
                pic.close();
                canvas.hidden = false; none.hidden = true;
                old.hidden = live && age < 5;
                old.textContent = age >= 5 ? `Frozen for ${age < 90 ? Math.round(age) + ' s' : Math.round(age / 60) + ' min'}` : 'Frozen';
            } catch (e) { /* the next one */ }
        }));
        looking = false;
    }

    // ---------------------------------------------------------------- what is pressed
    root.addEventListener('click', e => {
        const b = e.target.closest('[data-do]');
        if (!b || !now) return;
        const what = b.dataset.do;
        if (what === 'video' || what === 'audio') { if (now.mode !== what) use.mode(what).then(refresh); }
        else if (what === 'view') use.view();
        else if (what === 'sound') use.sound();
        else if (what === 'leave') use.leave();
        else if (what === 'test') go('test');
        else if (what === 'back') go('main');
        else if (what === 'start') post('test');
        else if (what === 'stop' || what === 'stop-test') post('stop');
        else if (what === 'delete') {
            if (sure > Date.now()) { sure = 0; post('delete'); }
            else { sure = Date.now() + 5000; draw(); setTimeout(() => { if (shown) draw(); }, 5100); }
        }
    });
    function go(to) {
        at = to;
        sure = 0;
        draw();
        if (use.focus) use.focus($(to === 'test' ? ($('start') && !$('start').disabled ? 'start' : 'back') : 'test'));
        if (to === 'main') look();
    }
    return {
        open() {
            if (shown) return;
            shown = true;
            micDraw();
            if (now) draw();
            refresh().then(look);
            timer = setInterval(() => { if (Date.now() - asked > 5000) refresh(); look(); }, EVERY);
            tick = setInterval(() => { clock(); micDraw(); }, 500);
        },
        close() {
            if (!shown) return;
            shown = false;
            clearInterval(timer);
            clearInterval(tick);
            if (!now || !now.test.busy) at = 'main';
        },
        state: take,
        back() { if (at === 'main') return false; go('main'); return true; },
        testing: () => !!(now && now.test.busy),
        say: () => now,
    };
}
