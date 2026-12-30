/*
 * A phone or tablet as the prompter's screen (prompter.html, prompter_screens.py).
 *
 * It follows and never leads anybody: what it sends is what it is (`screen`), that it is there (`still`), and how far a
 * steady script has come (`steady_at`). A script goes on moving through a short loss of the Wi-Fi: at a steady speed for
 * as long as it lasts, and by voice to the end of the line.
 *
 * On a television it is a frame in tv.html (`?in=tv`), begun without a touch and set from there (window.prompterLook).
 *
 * No newer JavaScript than Safari 13.4 has (tests/test_prompter_screens.py looks).
 */
'use strict';
(function () {
    const $ = id => document.getElementById(id);
    const glass = $('glass'), script = $('script'), film = $('awake');
    const now = () => performance.now() / 1000;
    const onTv = /[?&]in=tv(&|$)/.test(location.search), keptOn = /[?&]awake=1(&|$)/.test(location.search);     // keptOn: the TV app sees to it

    // ------------------------------------------------------- how this screen is set
    const store = {
        get(k) { try { return localStorage.getItem('piprompter.' + k); } catch (e) { return null; } },
        set(k, v) { try { localStorage.setItem('piprompter.' + k, v); } catch (e) { /* for this visit only */ } },
    };
    let look = { size: null, margin: 6, mirror: false, flip: false };
    try { look = Object.assign(look, JSON.parse(store.get('screen') || '{}')); } catch (e) { /* as new */ }
    // One name for this tab, the same after a reload, so a remote's list has it once
    const id = (() => {
        const made = () => Array.from(crypto.getRandomValues(new Uint8Array(8)), b => ('0' + b.toString(16)).slice(-2)).join('');
        try { const kept = sessionStorage.getItem('piprompter.id') || made(); sessionStorage.setItem('piprompter.id', kept); return kept; } catch (e) { return made(); }
    })();
    const suits = () => Math.round(Math.sqrt(innerWidth * innerHeight) * 0.06);     // about 59 on an iPad, 34 on a phone
    const size = () => Math.min(240, Math.max(16, look.size === null ? suits() : look.size));
    function setLook(change) {
        look = Object.assign({}, look, change);
        store.set('screen', JSON.stringify(look));
        dress();
        tellScreen();
    }

    // ------------------------------------------------------- the script and its place
    let words = [], html = null, at = 0, total = 0, shared = {}, retakes = { running: false, spans: [] };
    let how = 'voice', wpm = 140, running = false, leads = false;
    let prompting = false, paused = false, listening = false, microphone = true, freestyle = false;
    let eye = 0;
    const glider = new Glider(script, y => 'translate3d(0, ' + (eye - y).toFixed(2) + 'px, 0)');
    const motion = glider.m;
    const held = () => how === 'steady' ? !running : paused || !prompting;

    function light(colour) {
        const n = parseInt(String(colour || '').slice(1), 16) || 0;
        return 0.2126 * (n >> 16) + 0.7152 * (n >> 8 & 255) + 0.0722 * (n & 255);
    }
    // The colours, the font and the reading line are the prompter's; the rest is this screen's own
    function dress() {
        const s = shared, r = document.documentElement.style;
        if (s.textColor) {
            r.setProperty('--text', s.textColor); r.setProperty('--dim', s.dimColor); r.setProperty('--now', s.highlightColor);
            r.setProperty('--page', light(s.textColor) < light(s.backgroundColor) ? s.backgroundColor : 'var(--gg-picture)');
            r.setProperty('--font-family', s.fontFamily); r.setProperty('--line-height', s.lineHeight);
            script.classList.toggle('skip-headers', !!s.skipHeaders);
            if (s.theme) document.documentElement.dataset.ggTheme = s.theme;
        }
        r.setProperty('--size', size() + 'px');
        r.setProperty('--sides', look.margin + 'vw');
        glass.classList.toggle('mirror', !!look.mirror);
        glass.classList.toggle('flip', !!look.flip);
        const line = Number(s.eyeLine), percent = isFinite(line) && line ? Math.min(80, Math.max(10, line)) : 35;
        $('eye').style.top = percent + '%';
        $('eye').hidden = s.showEyeLine === false;
        eye = glass.clientHeight * percent / 100;
        layout();
        $('size-now').textContent = 'Text ' + size();
        $('sides-now').textContent = 'Sides ' + look.margin + '%';
        $('mirror').setAttribute('aria-pressed', !!look.mirror);
        $('card-mirror').setAttribute('aria-pressed', !!look.mirror);
        $('flip').setAttribute('aria-pressed', !!look.flip);
    }
    // Another size, another script, a turned tablet: the rows are measured again and the place kept
    function layout() {
        if (!words.length) { glider.stop(); script.style.transform = 'none'; return; }
        const rows = [];
        words.forEach((el, i) => { if (el) rows.push([i, el.offsetTop + el.offsetHeight / 2]); });
        motion.layout(new ScriptRows(rows), now());
        motion.choose(how, wpm, held(), now());
        glider.on = true;
        glider.draw();
    }
    function build(next) {
        html = next || '';
        script.innerHTML = html;            // made by the prompter from the person's own script, as on its own page
        words = [];
        script.querySelectorAll('.word').forEach(el => { const i = parseInt(el.dataset.wordIndex, 10); if (!isNaN(i)) words[i] = el; });
        mark(true);
        paintRetakes();
        layout();
    }
    let marked = 0;
    function mark(all) {
        const from = all ? 0 : Math.min(marked, at), to = all ? words.length : Math.max(marked, at);
        for (let i = from; i < to; i++) if (words[i]) words[i].classList.toggle('spoken', i < at);
        marked = at;
    }
    function place(word, snap) {
        at = Math.max(0, Math.floor(word));
        mark();
        if (!glider.on) return;
        if (snap) motion.place(word, now()); else motion.go(word, now());
        glider.draw();
    }
    function moves() { if (glider.on) { motion.choose(how, wpm, held(), now()); glider.draw(); } script.classList.toggle('steady', how === 'steady'); }
    function takeMover(m) { if (m) { how = m.how; wpm = m.wpm; running = !!m.running; } }
    function paintRetakes() {
        script.querySelectorAll('.retake').forEach(el => el.classList.remove('retake', 'retake-now'));
        (retakes.spans || []).forEach((span, n) => {
            for (let i = span[0]; i <= span[1]; i++) if (words[i]) { words[i].classList.add('retake'); if (retakes.running && n === 0) words[i].classList.add('retake-now'); }
        });
        script.classList.toggle('retaking', !!retakes.running);
        $('retake').hidden = !retakes.running;
        $('retake').textContent = retakes.running ? 'Retake ' + retakes.at + ' of ' + retakes.of + ': read the red line' : '';
    }

    // ------------------------------------------------------- what the reader is told
    let gone = false, heardTimer = 0;
    function say() {
        const [text, warn] = gone ? ['No connection to the prompter, reconnecting', true]
            : freestyle ? ['Recording without a script', false]
            : !words.length ? ['No script yet. Choose one on the remote', false]
            : !prompting ? ['Ready. Press Start on the remote', false]
            : !listening && how !== 'steady' ? ['Getting ready to listen', false]
            : paused ? ['Paused', false]
            : !microphone && how !== 'steady' ? ['No microphone: scroll from the remote', true] : ['', false];
        $('said').hidden = !text;
        $('said').textContent = text;
        $('said').className = warn ? 'warn' : '';
    }

    function hear(d) {
        switch (d.type) {
            case 'init': {
                shared = d.settings || {}; total = d.totalWords || 0; retakes = d.retakes || retakes;
                prompting = !!d.prompting; paused = !!d.paused; listening = !!d.listening; microphone = d.microphone !== false; freestyle = !!d.freestyle;
                takeMover(d.mover);
                if (d.tracking) motion.feel(d.tracking.scroll_feel || 'normal');
                const word = how === 'steady' && prompting && d.mover ? d.mover.word : d.wordIndex || 0, same = html === d.scriptHtml && glider.on;
                if (!same) build(d.scriptHtml);
                dress(); moves(); paintRetakes();
                // Back after a short loss: carried on with, and only moved if it is somewhere else by now
                if (!same) place(word, true);
                else if (how === 'steady' && prompting) motion.lean(word, now());
                else if (Math.abs(word - motion.word(now())) > 10) place(word);
                else { motion.hear(word, true, now()); at = Math.floor(word); mark(); }
                if (glider.on) glider.draw();
                break;
            }
            case 'script_updated':
                total = d.totalWords || 0;
                if (d.wordIndex !== undefined && d.wordIndex !== null) at = d.wordIndex; else if (!prompting) at = 0;
                build(d.scriptHtml); place(at, true);
                break;
            case 'settings_updated': shared = d.settings || shared; dress(); break;
            case 'tracking_settings_updated': if (d.tracking) motion.feel(d.tracking.scroll_feel || 'normal'); break;
            case 'position': {
                if (paused || how === 'steady') break;
                const s = d.smooth || { on: true, age: 0 };
                motion.hear(Math.max(0, d.wordIndex - 1), s.on, now(), s.age || 0);
                glider.draw();
                if (d.wordIndex !== at) { at = d.wordIndex; mark(); }
                break;
            }
            case 'steady_at':
                if (how !== 'steady' || leads) break;
                motion.lean(d.word, now()); glider.draw(); at = Math.floor(d.word);
                break;
            case 'lead': leads = d.on; if (leads) { motion.lean(null, now()); glider.draw(); } break;
            case 'nudge': motion.nudge(d.rows, now()); glider.draw(); break;
            case 'mover': takeMover(d); moves(); break;
            case 'jump_to': place(d.wordIndex); break;
            case 'reset': place(0); break;
            case 'paused': paused = !!d.paused; moves(); break;
            case 'listening': if (!freestyle) { listening = true; microphone = d.microphone !== false; } break;
            case 'audio_status': microphone = !!d.ok; break;
            case 'freestyle': freestyle = !!d.freestyle; break;
            case 'prompting_state':
                if (d.freestyle) break;
                if (d.prompting && !prompting) openBar(false);      // never over a read
                prompting = !!d.prompting; paused = !!d.paused;
                if (!prompting) { listening = false; running = false; }
                moves();
                if (prompting && d.wordIndex !== undefined && d.wordIndex !== null) place(d.wordIndex);
                break;
            case 'retakes': retakes = d; paintRetakes(); break;
            case 'look': setLook(d.look || {}); break;
            case 'heard':               // voice control: what it heard, or asks
                $('heard').textContent = d.say || '';
                $('heard').hidden = !d.say;
                clearTimeout(heardTimer);
                heardTimer = setTimeout(() => { $('heard').hidden = true; }, (d.seconds || 4) * 1000);
                break;
        }
        if (d.type !== 'still' && d.type !== 'position' && d.type !== 'steady_at') say();
    }
    // How far a steady script has come here: believed only while this screen is in charge
    setInterval(() => {
        if (how !== 'steady' || !running || !glider.on || document.hidden) return;
        const word = motion.word(now());
        if (leads) at = Math.floor(word);
        send({ type: 'steady_at', word: +word.toFixed(2) });
    }, 500);

    // ------------------------------------------------------- the connection
    let ws = null, heardAt = 0, retry = null, goneTimer = null;
    function send(d) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(d)); }
    function tellScreen() { send({ type: 'screen', touch: navigator.maxTouchPoints > 1, id, name: deviceName(), look, shown: size(), ready: started && !document.hidden, awake: awake() }); }
    function connect() {
        clearTimeout(retry); retry = null;
        const mine = new WebSocket((location.protocol === 'https:' ? 'wss://' : 'ws://') + location.host + '/ws?as=prompter');
        ws = mine; heardAt = now(); leads = false;
        mine.onopen = tellScreen;
        mine.onmessage = e => {
            if (ws !== mine) return;
            heardAt = now();
            if (goneTimer || gone) { clearTimeout(goneTimer); goneTimer = null; gone = false; say(); }
            hear(JSON.parse(e.data));
        };
        mine.onclose = () => { if (ws === mine) lost(); };
    }
    function lost() {
        const old = ws;
        ws = null; leads = false;
        if (old) { try { old.close(); } catch (e) { /* gone already */ } }
        motion.lean(null, now()); if (glider.on) glider.draw();
        if (!goneTimer && !gone) goneTimer = setTimeout(() => { goneTimer = null; gone = true; say(); }, 1500);
        if (!retry) retry = setTimeout(connect, 1000);
        stillIn();
    }
    // A browser isn't told when the Wi-Fi goes: with nothing heard for a while, it is taken as gone and tried again
    setInterval(() => {
        if (document.hidden || !ws) return;
        if (now() - heardAt > 6) lost(); else send({ type: 'still' });
    }, 2000);
    document.addEventListener('visibilitychange', () => {
        if (document.hidden) { tellScreen(); return; }
        if (started) keepAwake();
        if (!ws || now() - heardAt > 6) { if (ws) lost(); clearTimeout(retry); connect(); } else tellScreen();
        if (glider.on) glider.draw();
    });

    // ------------------------------------------------------- the screen stays on
    // The proper way needs https, which a prompter on a home network hasn't got. A silent film that plays does it too
    let lock = null, started = false, wasAwake = false;
    const awake = () => keptOn || !!lock || started && !film.paused;
    async function keepAwake() {
        if (keptOn) return;             // and no film, which is work for a TV
        if (navigator.wakeLock) {
            try {
                if (!lock) { lock = await navigator.wakeLock.request('screen'); lock.addEventListener('release', () => { lock = null; awakeSay(); }); }
                awakeSay();
                return;
            } catch (e) { lock = null; }
        }
        try { await film.play(); } catch (e) { /* tried again at the next touch */ }
        awakeSay();
    }
    // Not `loop`: Safari lets the screen sleep during a film that loops by itself
    film.addEventListener('timeupdate', () => { if (film.currentTime > 5) film.currentTime = Math.random(); });
    film.addEventListener('ended', () => { film.currentTime = 0; if (started) keepAwake(); });
    film.addEventListener('pause', () => { if (started && !lock && !document.hidden) setTimeout(() => { if (film.paused && !document.hidden) keepAwake(); }, 500); });
    film.addEventListener('playing', awakeSay);
    const apple = /iPhone|iPad|iPod/.test(navigator.userAgent) || /Macintosh/.test(navigator.userAgent) && navigator.maxTouchPoints > 1;
    function awakeSay() {
        $('sleepy').textContent = !started || awake() ? '' : 'This screen may switch itself off. '
            + (apple ? 'Turn off Low Power Mode, and set Settings, Display & Brightness, Auto-Lock to Never.' : 'Set it to stay on in the device’s display settings.');
        if (awake() !== wasAwake) { wasAwake = awake(); tellScreen(); }
    }

    // ------------------------------------------------------- the whole screen
    const root = document.documentElement;
    const inFull = () => !!(document.fullscreenElement || document.webkitFullscreenElement);
    const canFull = !!(document.fullscreenEnabled || document.webkitFullscreenEnabled);
    const asApp = navigator.standalone === true || matchMedia('(display-mode: standalone)').matches;
    function fullScreen(on) {
        const go = on ? root.requestFullscreen || root.webkitRequestFullscreen : document.exitFullscreen || document.webkitExitFullscreen;
        if (!go) return;
        const done = go.call(on ? root : document);
        if (done && done.catch) done.catch(() => { /* refused: it is as it was */ });
    }
    function fullSay() { $('full').hidden = !canFull || asApp; $('full').textContent = inFull() ? 'Leave full screen' : 'Full screen'; }
    document.addEventListener('fullscreenchange', fullSay);
    document.addEventListener('webkitfullscreenchange', fullSay);
    addEventListener('keydown', e => {          // Alt+Enter, as on every page. It presses nothing else
        if (e.key !== 'Enter' || !e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
        e.preventDefault();
        e.stopImmediatePropagation();
        if (!e.repeat && canFull) fullScreen(!inFull());
    }, true);

    // ------------------------------------------------------- touches
    let byHand = false, shutTimer = null;
    function openBar(on) {
        clearTimeout(shutTimer);
        byHand = on;
        $('bar').hidden = !on;
        if (on) { fullSay(); awakeSay(); shutTimer = setTimeout(() => openBar(false), 20000); }
    }
    let press = null, from = null;
    const letGo = () => { clearTimeout(press); press = null; };
    glass.addEventListener('pointerdown', e => {
        from = [e.clientX, e.clientY];
        letGo();
        // In a read a knock does nothing: it has to be held
        if (prompting) press = setTimeout(() => { press = null; openBar(true); }, 700);
    });
    glass.addEventListener('pointermove', e => { if (from && Math.hypot(e.clientX - from[0], e.clientY - from[1]) > 12) letGo(); });
    ['pointerup', 'pointercancel', 'pointerleave'].forEach(n => glass.addEventListener(n, letGo));
    glass.addEventListener('contextmenu', e => e.preventDefault());
    glass.addEventListener('touchmove', e => e.preventDefault(), { passive: false });
    glass.addEventListener('click', () => {
        if (started && !awake()) keepAwake();
        if (!prompting) openBar($('bar').hidden);
    });
    $('bar').addEventListener('click', () => { if (byHand) openBar(true); }, true);
    const step = (to, by, least, most) => Math.min(most, Math.max(least, to + by));
    $('size-less').addEventListener('click', () => setLook({ size: step(size(), size() > 60 ? -4 : -2, 16, 240) }));
    $('size-more').addEventListener('click', () => setLook({ size: step(size(), size() >= 60 ? 4 : 2, 16, 240) }));
    $('sides-less').addEventListener('click', () => setLook({ margin: step(look.margin, -1, 0, 30) }));
    $('sides-more').addEventListener('click', () => setLook({ margin: step(look.margin, 1, 0, 30) }));
    $('mirror').addEventListener('click', () => setLook({ mirror: !look.mirror }));
    $('card-mirror').addEventListener('click', () => setLook({ mirror: !look.mirror }));
    $('flip').addEventListener('click', () => setLook({ flip: !look.flip }));
    $('full').addEventListener('click', () => fullScreen(!inFull()));
    $('done').addEventListener('click', e => { e.stopPropagation(); openBar(false); });
    // One touch does all that a browser wants a touch for: the whole screen, and the film that keeps it on
    function begin() {
        started = true;
        $('card').hidden = true;
        keepAwake();
        dress(); say(); tellScreen();
    }
    $('begin').addEventListener('click', () => { if (canFull && !asApp) fullScreen(true); begin(); });

    // ------------------------------------------------------- begun
    const name = deviceName();
    $('card-title').textContent = 'Use this ' + (/^(iPhone|iPad|Mac|Chromebook)$/.test(name) ? name : /phone/i.test(name) ? 'phone' : /tablet/i.test(name) ? 'tablet' : 'device') + ' as the prompter';
    $('tip').textContent = !apple ? 'Keep it plugged in for a long read.'
        : (canFull || asApp ? '' : 'For the whole screen: tap Share, Add to Home Screen, then open it from there. It asks to be let in once more. ')
            + 'Keep it plugged in, with Low Power Mode off, or the screen may go dark.';
    let turned = null;
    addEventListener('resize', () => { clearTimeout(turned); turned = setTimeout(() => { dress(); tellScreen(); }, 120); });
    if (document.fonts && document.fonts.addEventListener) document.fonts.addEventListener('loadingdone', () => dress());
    dress();
    say();
    connect();
    if (onTv) { window.prompterLook = { set: setLook, size, look: () => look }; begin(); }
}());
