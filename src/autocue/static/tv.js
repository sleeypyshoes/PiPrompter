/*
 * A television as a screen (tv.html): the script, the cameras, or both.
 *
 * It is a page around two others: the script is /prompter, the same as on a tablet, and the cameras are multicam's own
 * page, handed the remote's presses as it is handed a controller's (multicam's docs/prompter.md). This page keeps the
 * focus itself, as a frame that had it would swallow the presses.
 *
 * The arrows, OK and Back are all a TV's remote has. Where cameras show, they walk the cameras, and Back opens the bar.
 * Where only the script shows, any of them opens it. In the TV app, Back with the bar open leaves the app (tvBack).
 *
 * No newer JavaScript than Safari 13.4 has (tests/test_tv.py looks).
 */
'use strict';
(function () {
    const $ = id => document.getElementById(id);
    const VIEWS = ['script', 'cams', 'both'];
    const inApp = /GorillagearTV\//.test(navigator.userAgent);      // it keeps the screen on, and has a Back of its own
    const store = {
        get(k) { try { return localStorage.getItem('piprompter.' + k); } catch (e) { return null; } },
        set(k, v) { try { localStorage.setItem('piprompter.' + k, v); } catch (e) { /* for this visit only */ } },
    };
    const hasCams = () => view === 'cams' || view === 'both', hasScript = () => view === 'script' || view === 'both';
    let view = '';

    // ------------------------------------------------------- what shows
    function show(next) {
        view = next;
        store.set('tv', view);
        $('start').hidden = true;
        $('views').className = view;
        $('script').hidden = !hasScript();
        $('cams').hidden = !hasCams();
        // A frame that isn't seen is emptied: each viewer is work for the prompter, and for the TV
        if (!hasScript()) $('script-frame').removeAttribute('src');
        else if (!$('script-frame').hasAttribute('src')) $('script-frame').src = '/prompter?in=tv' + (inApp ? '&awake=1' : '');
        if (hasCams()) camsLook(); else camsEmpty();
        $('more').hidden = inApp;
        openBar(false);
        focus();
    }
    function start() {
        $('start').hidden = false;
        $('start').querySelector('[data-view="' + (view || 'script') + '"]').focus();
    }

    // ------------------------------------------------------- the cameras
    const cams = { origin: '', ready: false, grants: 0, asking: false, theme: '', themed: false };
    function camsSay(text) { $('why').hidden = !text; $('why').textContent = text; }
    function camsEmpty() {
        $('cams-frame').removeAttribute('src');
        Object.assign(cams, { origin: '', ready: false, grants: 0, theme: '', themed: false });
        camsSay('');
    }
    // multicam is at the address this page came from, on its own port, unless the prompter knows it to be elsewhere
    function camsBase(st) {
        let u = null;
        try { u = new URL(st.url); } catch (e) { u = null; }
        const here = !u || ['127.0.0.1', 'localhost', '[::1]'].indexOf(u.hostname) >= 0;
        return here ? 'http://' + location.hostname + ':' + st.port : u.origin;
    }
    async function camsLook() {
        if (!hasCams() || cams.asking || cams.origin) return;
        cams.asking = true;
        let why = '', st = null;
        try {
            const r = await fetch('/multicam', { cache: 'no-store' });
            st = r.ok ? await r.json() : null;
            why = !st ? 'The prompter didn’t say where the cameras are. Trying again.'
                : location.protocol === 'https:' ? 'The cameras only show on the prompter’s own Wi-Fi.'
                : !st.up ? 'Multicam isn’t running. Open it, and the cameras show here.'
                : st.phones === false ? 'Multicam is closed to other screens. Turn it on there: Cameras, Phones and tablets.' : '';
        } catch (e) { why = 'Can’t reach the prompter. Trying again.'; }
        cams.asking = false;
        if (!hasCams()) return;
        camsSay(why);
        if (why) return;
        cams.origin = camsBase(st);
        $('cams-frame').src = cams.origin + '/?view=glass';         // its sizes for a screen read from afar
    }
    function toCams(message) { if (cams.origin) $('cams-frame').contentWindow.postMessage(message, cams.origin); }
    const press = action => toCams({ type: 'multicam-pad', action });
    async function camsGrant() {
        const at = cams.origin;
        const no = 'The cameras didn’t let this TV in. On the prompter, remove this TV from the devices and let it in again.';
        if (cams.grants >= 3) { camsSay(no); return; }
        cams.grants++;
        let d = {};
        try {
            const r = await fetch('/camera-access', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ do: 'grant' }) });
            d = await r.json();
        } catch (e) { /* said below */ }
        if (cams.origin !== at) return;
        if (typeof d.code === 'string' && d.code) toCams({ type: 'multicam-grant', code: d.code });
        else camsSay(d.closed ? 'Multicam is closed to other screens. Turn it on there: Cameras, Phones and tablets.' : no);
    }
    addEventListener('message', e => {
        const d = e.data;
        if (!cams.origin || e.source !== $('cams-frame').contentWindow || e.origin !== cams.origin || !d) return;
        if (d.type === 'multicam-needs-grant') { cams.ready = false; camsGrant(); }
        else if (d.type === 'multicam-grant-refused') { cams.grants = 3; camsGrant(); }
        else if (d.type === 'multicam-pad') {
            if (d.ready) {
                camsSay('');
                Object.assign(cams, { ready: true, grants: 0, themed: d.theme === true, theme: '' });
                // Only the pictures, until OK on one. Record all starts a whole shoot: that stays on the prompter and its remote
                toCams({ type: 'multicam-host', clean: true, recordFloat: false });
                toCams({ type: 'multicam-set-clean', on: true });
                dress();
                if ($('bar').hidden && $('start').hidden) press('enter');
            } else if (d.back || d.edge === 'up') openBar(true);
        }
    });
    // Closed and opened again, or restarted with an update: looked for until it is back
    async function camsStill() {
        if (!hasCams() || document.hidden) return;
        if (!cams.origin) { camsLook(); return; }
        try {
            const r = await fetch('/multicam', { cache: 'no-store' });
            if (r.ok && !(await r.json()).up) { camsEmpty(); camsLook(); }
        } catch (e) { /* the prompter is restarting */ }
    }

    // ------------------------------------------------------- the colours are the prompter's
    function scriptPage() {
        try { return hasScript() && $('script-frame').contentWindow.prompterLook || null; } catch (e) { return null; }
    }
    function wear(theme) {
        if (theme && document.documentElement.dataset.ggTheme !== theme) { document.documentElement.dataset.ggTheme = theme; store.set('tv-theme', theme); }
    }
    function dress() {
        if (scriptPage()) wear($('script-frame').contentDocument.documentElement.dataset.ggTheme);
        const theme = document.documentElement.dataset.ggTheme;
        if (cams.ready && cams.themed && cams.theme !== theme) { cams.theme = theme; toCams({ type: 'multicam-host', theme }); }
    }

    // ------------------------------------------------------- the bar
    let shut = null;
    function barSay() {
        document.querySelectorAll('#bar [data-view]').forEach(b => b.setAttribute('aria-pressed', b.dataset.view === view));
        const page = scriptPage();
        $('script-set').hidden = !page;
        if (page) { $('size-now').textContent = page.size(); $('mirror').setAttribute('aria-pressed', !!page.look().mirror); }
    }
    function openBar(on) {
        clearTimeout(shut);
        const was = !$('bar').hidden;
        $('bar').hidden = !on;
        if (on) {
            barSay();
            shut = setTimeout(() => openBar(false), 10000);
            $('said').hidden = true;
            if (!was) { press('leave'); $('bar').querySelector('[data-view="' + view + '"]').focus(); }
        } else if (was) {
            document.activeElement.blur();
            if (hasCams()) press('enter');
        }
    }
    let saidTimer = null;
    function say(text, warn, ms) {
        clearTimeout(saidTimer);
        $('said').textContent = text; $('said').hidden = !text; $('said').className = warn ? 'warn' : '';
        if (ms) saidTimer = setTimeout(() => { $('said').hidden = true; }, ms);
    }
    const step = by => { const p = scriptPage(); if (p) { p.set({ size: Math.min(240, Math.max(16, p.size() + by)) }); openBar(true); } };
    $('size-less').addEventListener('click', () => step(-4));
    $('size-more').addEventListener('click', () => step(4));
    $('mirror').addEventListener('click', () => { const p = scriptPage(); if (p) { p.set({ mirror: !p.look().mirror }); openBar(true); } });
    document.querySelectorAll('[data-view]').forEach(b => b.addEventListener('click', () => show(b.dataset.view)));
    $('cover').addEventListener('click', () => openBar($('bar').hidden));
    $('more').addEventListener('click', () => openBar($('bar').hidden));
    $('bar-hint').textContent = inApp ? 'Down puts this away. Back leaves the app.' : 'Down puts this away.';

    // ------------------------------------------------------- the TV's remote
    // To the nearest button that way: a row's neighbours first, else the closest in the row above or below
    function walk(box, way) {
        const all = Array.prototype.filter.call(box.querySelectorAll('button'), b => b.offsetParent), at = all.indexOf(document.activeElement);
        if (at < 0) { if (all[0]) all[0].focus(); return true; }
        const a = all[at].getBoundingClientRect(), flat = way === 'left' || way === 'right', sign = way === 'left' || way === 'up' ? -1 : 1;
        let best = null, least = Infinity;
        all.forEach(b => {
            const r = b.getBoundingClientRect(), x = (r.left + r.right - a.left - a.right) / 2, y = (r.top + r.bottom - a.top - a.bottom) / 2;
            const on = (flat ? x : y) * sign, off = Math.abs(flat ? y : x);
            if (on < 4 || flat && off > a.height / 2) return;
            const far = flat ? on : on * 10 + off;
            if (far < least) { least = far; best = b; }
        });
        if (best) best.focus();
        return !!best;
    }
    const KEYS = { ArrowUp: 'up', ArrowDown: 'down', ArrowLeft: 'left', ArrowRight: 'right', Enter: 'a', Escape: 'b', GoBack: 'b', BrowserBack: 'b' };
    // Back. False: nothing here to go back from, and the app may close
    function back() {
        if (!$('start').hidden) return false;
        if (!$('bar').hidden) { if (inApp) return false; openBar(false); return true; }
        if (hasCams() && cams.ready) press('b'); else openBar(true);        // multicam closes what is open, or says there is nothing
        return true;
    }
    addEventListener('keydown', e => {
        const way = KEYS[e.key];
        if (!way || e.ctrlKey || e.altKey || e.metaKey) return;
        if (way === 'a' && e.repeat) { e.preventDefault(); return; }
        const box = !$('start').hidden ? $('start') : !$('bar').hidden ? $('bar') : null;
        if (way === 'b') { if (back()) e.preventDefault(); return; }
        if (box) {
            if (way === 'a') return;                    // the button's own press
            e.preventDefault();
            const moved = walk(box, way);
            if (box !== $('bar')) return;
            if (!moved && way === 'down') openBar(false); else openBar(true);       // its time starts again
            return;
        }
        e.preventDefault();
        if (hasCams() && cams.ready) press(way); else openBar(true);
    });
    window.tvBack = back;
    // A frame that takes the focus (a click in it, or its page asking for it) would have the next presses
    addEventListener('blur', () => setTimeout(() => { if (document.activeElement && document.activeElement.tagName === 'IFRAME') { document.activeElement.blur(); focus(); } }, 0));

    // ------------------------------------------------------- begun
    let lost = 0;
    async function still() {
        if (document.hidden) return;
        try {
            const r = await fetch('/camera-access', { cache: 'no-store' });
            if (r.ok && (await r.json()).shut === true) { location.reload(); return; }      // removed: the page that asks to be let in
            if (lost >= 2) say('', false);
            lost = 0;
        } catch (e) { if (++lost === 2) say('No connection to the prompter, trying again', true); }
        camsStill();
        dress();
    }
    setInterval(still, 4000);
    document.addEventListener('visibilitychange', still);
    $('script-frame').addEventListener('load', dress);
    wear(store.get('tv-theme'));
    const before = store.get('tv');
    if (VIEWS.indexOf(before) >= 0) { show(before); say('Back: change what shows', false, 6000); } else start();
}());
