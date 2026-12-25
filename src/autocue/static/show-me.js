/**
 * "Show me how", on the prompter's screen and on the remote: ShowMe(root, { remote, post, say, ... }).
 *
 * It only draws what the prompter says (practice.py) and sends back what was pressed, so both screens show the same step.
 * The words are practice.json's. What it asks of the page it is on:
 *   say(text, level)      a message in the corner
 *   settings()            the display settings
 *   press(action, pad)    what the person's own button (pad) or key for an action is called; "" when it has none
 *   focus(el), focused()  the controller's highlight
 *   changed()             it opened, shut, or can be carried on from
 */
function ShowMe(root, page) {
    const make = html => { const t = document.createElement('template'); t.innerHTML = html; return t.content; };
    const esc = t => String(t == null ? '' : t).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
    const remote = !!page.remote;
    let L = null, S = { screen: '' }, drawn = '', asked = false, mics = null, where = null, timer = null;
    // What is in the person's hands. Touch only where the screen says it has it; the last one used wins
    let dev = navigator.maxTouchPoints > 0 && matchMedia('(any-pointer: coarse)').matches ? 'touch' : 'key';

    const step = () => (L && S.step >= 0 ? L.steps[S.step] : null);
    const reading = () => S.screen === 'read' && !S.menu;
    // On a phone the welcome waits to be asked for: it is the prompter that greets people
    const isOpen = () => !!L && !!S.screen && (!remote || asked || S.step >= 0);
    const mirrored = () => {
        const s = page.settings(), on = !remote && (S.screen === 'read' || s.mirrorMenus);
        return { h: !!(on && s.mirrorHorizontal), v: !!(on && s.mirrorVertical) };
    };

    async function post(what, to) {
        try {
            const r = await fetch('/practice', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ do: what, to }) });
            const d = await r.json().catch(() => ({}));
            if (!r.ok) page.say(d.error || 'That didn\'t work', 'warning');
            else arrived(d);
        } catch (e) { page.say('No connection to the prompter', 'error'); }
    }

    // ------------------------------------------------------------- the pieces
    const btn = (what, html, cls = '', off = false, to) => {
        const want = !S.menu && step() && step().do === what;
        return `<button type="button" id="sm-${what}${to === undefined ? '' : '-' + to}" data-do="${what}"${to === undefined ? '' : ` data-to="${esc(to)}"`} class="${cls}${want ? ' want' : ''}"${off ? ' disabled' : ''}>${html}</button>`;
    };
    const cap = t => `<kbd class="${dev}">${esc(t)}</kbd>`;
    const press = what => {
        if (S.screen === 'read' || what === 'menu') return page.press(what, dev === 'pad') || page.press(what, false);
        return dev === 'pad' ? 'A' : 'Enter';
    };
    const pill = () => (step() ? `<span class="sm-pill"><i></i>${L.practice}</span>` : '');
    const mark = '<span class="sm-mark"><b>PiPrompter</b><small>by <i class="gg-wordmark" role="img" aria-label="GorillaGear"></i></small></span>';
    const said = () => S.tip || step().say;
    const rec = () => (S.rec ? '&#10074;&#10074; Pause' : '&#9679; Record');
    const text = () => { let n = 0; return L.lines.map(l => `<p>${l.split(' ').map(w => `<span data-w="${n++}">${esc(w)}</span>`).join(' ')}</p>`).join(''); };
    const deaf = () => (S.deaf ? btn('steady', 'Move the words for me') : '');

    function coach() {
        const s = step();
        if (!s) return '';
        const how = !s.do ? (S.rec && !S.ready ? '<span class="sm-how soft">Getting ready to listen</span>' : deaf() || '<span class="sm-how soft">Keep going</span>')
            : dev === 'touch' ? `<span class="sm-how">Tap <b>${esc(s.touch)}</b></span>` : `<span class="sm-how">Press ${cap(press(s.do))}</span>`;
        const parts = new Set(L.steps.map(x => x.title)).size;
        return `<aside class="sm-coach"><div class="sm-say"><small>${S.part} of ${parts}</small><b>${esc(s.title)}</b><p>${esc(said())}</p></div>${how}
            ${btn('menu', `${dev === 'touch' ? '' : cap(press('menu'))} Menu`, 'quiet')}</aside>`;
    }

    const VIEWS = {
        welcome: () => `<div class="sm-mid"><h2>New to ${L.app}?</h2><p class="lead">${L.hello}</p>
            <div class="sm-row">${btn('lesson', `Show me how<small>About ${L.minutes} minutes</small>`, 'go big')}${btn('setup', 'Set up this prompter<small>For the owner, once</small>', 'big')}${btn('skip', 'Skip<small>I know my way round</small>', 'big')}</div>
            <p class="note">${L.again}</p></div>${mark}`,
        front: () => `<div class="sm-top"><div><h2>${S.chosen ? L.script : 'No script chosen'}</h2><p>${S.chosen ? L.about : 'Choose one to start'}</p></div><span class="sp"></span>${pill()}</div>
            <div class="sm-tiles">${btn('script', `<small>Project and script</small><b>${S.chosen ? L.project : 'None chosen'}</b><span>${S.chosen ? L.script : ''}</span><em>Choose a script</em>`, 'tile')}
            ${btn('mic', '<small>Mic and cameras</small><b>Sound only</b><span>Cameras off</span><em>Set up</em>', 'tile')}
            ${btn('last', '<small>Last session</small><b>None yet</b><span></span><em>Open</em>', 'tile')}</div>
            <footer>${btn('start', '&#9654; Start', 'go', !S.chosen)}<span class="sp"></span>${mark}</footer>`,
        scripts: () => `<header>${btn('back', '&#9664; Back')}<b>${L.project}</b><span class="sp"></span>${pill()}</header>
            <div>${btn('pick', `<b>${L.script}</b><span>${L.about}</span>`, 'item')}</div>`,
        read: () => `<div class="sm-bar">${btn('stop', '&#9724; Stop')}${btn('record', rec())}${btn('again', '&#8634; Read again')}${btn('smaller', 'A&minus;')}${btn('bigger', 'A+')}<span class="sp"></span>${pill()}</div>
            <div class="sm-script"><div class="sm-run">${text()}</div></div>`,
        done: () => `<div class="sm-mid"><h2>That's all you need</h2><p class="lead">Choose a script, press Record and talk. Everything else can wait until you need it.</p>
            <div class="sm-card">${L.card.map(([t, a]) => [t, page.press(a, dev !== 'key')]).filter(([, k]) => k).map(([t, k]) => `<div><span>${t}</span><kbd class="${dev === 'key' ? 'key' : 'pad'}">${esc(k)}</kbd></div>`).join('')}</div>
            <div class="sm-row">${btn('home', 'Go to the prompter', 'go')}${btn('lesson', 'Practise again')}</div>
            <p class="note">${dev === 'touch' ? 'These are the controller\'s buttons. While you read, tap the screen and the same things come up along the top.' : 'These are your own buttons. They can be changed in Settings.'}</p></div>`,
        setup: () => { const q = L.setup[S.question]; return `<header><b>Set up this prompter</b><span class="sp"></span><span class="soft">${S.question + 1} of ${L.setup.length}</span></header>
            <div class="sm-mid"><h2>${q.title}</h2><p class="lead">${q.say}</p>${ASK[q.id]()}</div>
            <footer>${btn('back', '&#9664; Back')}<span class="sp"></span>${btn('next', S.question === L.setup.length - 1 ? 'Finish' : 'Next', 'go')}</footer>`; },
    };
    const pick = (what, to, on, title, more, turn) => btn(what, `<span class="${turn ? 'turn' : ''}"><b>${esc(title)}</b>${more ? `<span>${esc(more)}</span>` : ''}</span>`, 'opt' + (on ? ' on' : ''), false, to);
    const ASK = {
        // Each is drawn the way it will look whichever is chosen now: straight on the panel, or turned for the glass
        glass: () => { const m = mirrored().h; return `<div class="sm-row">${pick('glass', 0, !S.glass, 'Can you read this?', 'Straight at the screen', m)}${pick('glass', 1, S.glass, 'Can you read this?', 'Through the glass', !m)}</div>`; },
        mic: () => `<div class="sm-level"><i></i></div><div class="sm-row wrap">${!mics ? '' : mics.length ? mics.map(m => pick('mic', m.index, m.on, m.name)).join('') : '<p class="note">No microphone is plugged in.</p>'}</div>`,
        phone: () => (where && where.url ? `<div class="sm-row"><p class="sm-addr">${esc(where.url.replace(/^https?:\/\//, ''))}</p><img src="/remote-qr.svg" alt="The address as a code to scan" onerror="this.remove()"></div>${where.network ? `<p class="note">The Wi-Fi is ${esc(where.network)}.</p>` : ''}`
            : `<p class="note">${where ? 'This prompter isn\'t on a network yet. You can join one in Settings, under Wi-Fi.' : ''}</p>`),
        after: () => `<div class="sm-row">${pick('after', 'auto', S.after === 'auto', 'Automatic', 'Does it all, then uploads')}${pick('after', 'manual', S.after === 'manual', 'Manual', 'Waits until you press Start')}</div>`,
        kit: () => `<div class="sm-row">${pick('greet', 1, S.greet, 'Yes', 'Greet people each time it starts')}${pick('greet', 0, !S.greet, 'No, just me', 'The button stays on the front page')}</div>`,
    };
    const MENU = () => `<div class="sm-menu"><div><h2>Practice paused</h2>${btn('carry', 'Carry on', 'go')}${btn('prev', 'Back a step', '', S.step === 0)}${btn('next', 'Skip this step')}${btn('leave', 'Leave practice')}
        <p class="note">Leave and the front page offers to carry on from here.</p></div></div>`;

    // The remote: the same step, laid out for a thumb
    function phone() {
        const s = step(), r = S.screen;
        let mid = '', act = '';
        if (r === 'welcome') { mid = `<h2>New to ${L.app}?</h2><p>${L.hello}</p><p class="soft">Start it here or on the prompter. Both follow along.</p>`; act = btn('lesson', 'Show me how', 'go') + btn('setup', 'Set up this prompter') + btn('skip', 'Skip'); }
        else if (r === 'setup') { const q = L.setup[S.question]; mid = `<h2>${q.title}</h2><p>${q.say}</p>${ASK[q.id]()}`; act = `<div class="two">${btn('back', '&#9664; Back')}${btn('next', S.question === L.setup.length - 1 ? 'Finish' : 'Next', 'go')}</div>`; }
        else if (r === 'done') { mid = '<h2>That\'s all you need</h2><p>The remote does the same as the prompter\'s own buttons.</p>'; act = btn('home', 'Close', 'go') + btn('lesson', 'Practise again'); }
        else if (r === 'read') { mid = `<div class="sm-ptext">${text()}</div>`; act = `<div class="two">${btn('smaller', 'A&minus;')}${btn('bigger', 'A+')}</div><div class="two">${btn('again', '&#8634; Read again')}${btn('stop', '&#9724; Stop')}</div>${btn('record', rec(), 'go')}`; }
        else if (r === 'scripts') mid = btn('pick', `<b>${L.script}</b><span>${L.project}</span>`, 'item');
        else { mid = btn('script', `<small>Project and script</small><b>${S.chosen ? L.script : 'Choose a script'}</b>`, 'item'); act = btn('start', '&#9654; Start', 'go', !S.chosen); }
        return `<header><b>${s ? L.practice : L.app}</b><span class="sp"></span>${s ? btn('menu', 'Menu', 'quiet') : ''}</header><div class="sm-pmid">${mid}</div>` +
            (s ? `<div class="sm-pcoach"><b>${esc(s.title)}</b> ${esc(said())}${deaf()}</div>` : '') + `<div class="sm-pact">${act}</div>${S.menu ? MENU() : ''}`;
    }

    // ------------------------------------------------------------- drawing it
    function draw() {
        root.hidden = !isOpen();
        look();
        if (root.hidden) { drawn = ''; root.replaceChildren(); return; }
        const m = mirrored(), html = remote ? phone() : `<div class="sm-page ${S.screen}${step() ? ' lesson' : ''}"><section>${VIEWS[S.screen]()}</section>${coach()}${S.menu ? MENU() : ''}</div>`;
        root.className = (remote ? 'sm-phone' : 'sm-glass') + (m.h ? ' mh' : '') + (m.v ? ' mv' : '');
        if (html !== drawn) {
            const at = page.focused && page.focused(), key = at && root.contains(at) ? at.id : '', was = drawn;
            drawn = html;
            root.replaceChildren(make(html));
            aim(was ? key : '');
        }
        place();
    }
    // The highlight goes to what the step waits for, and else stays where it was. None on the script, where nothing is chosen
    function wanted() {
        const all = [...root.querySelectorAll(S.menu ? '.sm-menu button' : 'button')].filter(b => !b.disabled);
        return all.find(b => b.classList.contains('want')) || all.find(b => b.classList.contains('go')) || all[0];
    }
    function aim(key) {
        if (remote) return;
        const kept = key && !(step() && !S.menu) && root.querySelector('#' + CSS.escape(key) + ':not(:disabled)');
        page.focus(reading() || dev === 'touch' ? null : (!S.menu || (kept && kept.closest('.sm-menu')) ? kept : null) || wanted());
        if (reading() || dev === 'touch') root.focus({ preventScroll: true });
    }
    function place() {
        if (S.screen !== 'read') return;
        const box = root.querySelector('.sm-script'), run = root.querySelector(remote ? '.sm-ptext' : '.sm-run');
        if (!run) return;
        if (box) {
            const s = page.settings();
            box.style.fontSize = Math.max(24, (Number(s.fontSize) || 72) + 8 * S.size) + 'px';
        }
        const all = [...run.querySelectorAll('[data-w]')], line = all[S.word] && all[S.word].parentNode;
        all.forEach((w, i) => { w.className = i < S.word ? 'gone' : w.parentNode === line ? 'now' : ''; });
        if (!line) return;
        if (box) {
            // The line being read stays at the top; a long one goes on by the row
            const row = all[S.word].offsetTop, high = all[S.word].offsetHeight;
            run.style.transform = `translateY(${-Math.max(line.offsetTop, row - high * 1.4)}px)`;
        } else run.scrollTop = line.offsetTop - 30;
    }

    // What the setup shows that is not the practice's own: asked for as its question comes up
    async function look() {
        const id = isOpen() && S.screen === 'setup' ? L.setup[S.question].id : '';
        if (id === look.at) return;
        look.at = id;
        clearInterval(timer);
        const ask = path => fetch(path, { cache: 'no-store' }).then(r => r.json());
        try {
            if (id === 'mic') {
                timer = setInterval(async () => {
                    const l = await ask('/level').catch(() => null), bar = root.querySelector('.sm-level i');
                    if (l && bar) { bar.style.transform = `scaleX(${Math.max(0, Math.min(1, (l.now + 60) / 60))})`; bar.className = l.clipping ? 'over' : ''; }
                }, 100);
                mics = (await ask('/sound-page')).mics;
            } else if (id === 'phone') where = await ask('/remote-address').catch(() => ({}));
            else return;
            draw();
        } catch (e) { /* it stays as it is, with Next still there */ }
    }
    async function change(path, body) {
        try {
            const r = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
            const d = await r.json().catch(() => ({}));
            if (!r.ok) { page.say(d.error || 'Couldn\'t change that', 'warning'); return; }
            if (d.mics) mics = d.mics;
            draw();
            post('told');
        } catch (e) { page.say('No connection to the prompter', 'error'); }
    }

    function act(what, to) {
        if (what === 'mic' && to !== undefined) change('/sound-page', { do: 'mic', to: Number(to) });
        else if (what === 'after') change('/footage', { after: to });
        else {
            if (remote && ['skip', 'home', 'leave'].includes(what)) asked = false;
            post(what, to === undefined ? undefined : Number(to));
        }
    }
    function using(what) { if (dev !== what) { dev = what; draw(); if (isOpen()) aim(''); } }

    root.addEventListener('pointerdown', e => { if (e.pointerType === 'touch') using('touch'); });
    root.addEventListener('click', e => {
        const b = e.target.closest('[data-do]');
        if (b) act(b.dataset.do, b.dataset.to);
    });
    addEventListener('resize', () => { if (isOpen()) place(); });

    function arrived(state) {
        if (!L) begin();            // the prompter was still starting when the page asked
        const was = S.screen + S.resume;
        S = { ...S, ...state };
        if (!S.screen) asked = false;
        draw();
        if (was !== S.screen + S.resume || !arrived.once) { arrived.once = true; page.changed(); }
    }
    let beginning = false;
    function begin() {
        if (beginning) return;
        beginning = true;
        fetch('/practice', { cache: 'no-store' }).then(r => r.json()).then(d => { L = d.lesson; arrived(d.state); }).catch(() => {}).finally(() => { beginning = false; });
    }
    begin();

    const BACK = { menu: 'carry', setup: 'back', scripts: 'back', welcome: 'skip', done: 'home' };
    const DIRS = { ArrowUp: 'up', ArrowDown: 'down', ArrowLeft: 'left', ArrowRight: 'right' };
    return {
        arrived, isOpen, reading, wanted, mirrored,
        label: () => (S.resume ? 'Carry on practising' : 'Show me how'),
        open: () => { asked = true; post('show'); },
        redraw: () => { if (isOpen()) { drawn = ''; draw(); } },
        // A controller's button, by what the person has it set to do
        pad: (i, action, press) => {
            using('pad');
            if (reading()) { if (action && action !== 'none') act(action); }
            else if (i === 0) press();
            else if (i === 1) act(S.menu ? 'carry' : BACK[S.screen] || 'menu');
            else if (action === 'menu') act('menu');
        },
        // The D-pad on the script: the text size, as in a read
        dir: way => { using('pad'); if (way === 'left' || way === 'right') act(way === 'right' ? 'bigger' : 'smaller'); },
        // A key. True when it was taken
        key: (e, action, move) => {
            if (e.key === 'Tab' || /^F\d+$/.test(e.key) || ['Shift', 'Control', 'Alt', 'Meta'].includes(e.key)) return false;
            using('key');
            if (reading()) { if (action && action !== 'none' && (!e.repeat || action === 'bigger' || action === 'smaller')) act(action); return true; }
            if (DIRS[e.key]) move(DIRS[e.key]);
            else if (e.repeat) return true;
            else if (e.key === 'Enter' || e.key === ' ') { const at = page.focused() && root.contains(page.focused()) ? page.focused() : wanted(); if (at) at.click(); }
            else if (e.key === 'Escape') act(S.menu ? 'carry' : BACK[S.screen] || 'menu');
            else if (action === 'menu') act('menu');
            return true;
        },
    };
}
