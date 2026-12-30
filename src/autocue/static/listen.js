/*
 * The microphone, live, in the headphones of the device this page is on. The same file is in the PiPrompter (its remote) and in
 * Multicam (the Cameras page). It only listens: nothing about the recording is changed.
 *
 * Listening({ url, changed(), say(text) })
 *   press()   the button: on or off. The first press on a page only asks (`asking`) whether headphones are in, as a loudspeaker
 *             would be heard by the microphone, and so be in the recording. A second press starts it
 *   stop()    off, for whatever reason
 *   on, asking, waiting     for the button: listening, asking, or listening with no sound coming
 *
 * The bare sound (16-bit mono, its rate in X-Rate) is played as it arrives: each piece is put on the clock about a tenth of a
 * second ahead. If the device falls behind or the sound stops coming, the clock starts again from now, so the delay never grows.
 * A player for a WAV stream gathers seconds of sound before it plays.
 */
'use strict';
function Listening(use) {
    const ASKS = 8000, AWAY = 10 * 60 * 1000;       // how long the question stays, and how long away still counts as listening
    const LOUD = 0.98, HOWL = 1.5;                  // a howl is as loud as can be for this many seconds, with no gap as in speech
    let on = false, asking = false, sure = false, waiting = false, ctx = null, gain = null, stopper = null, at = 0, loud = 0, last = 0, left = 0, asks = null, watch = null;
    const changed = () => use.changed();

    async function run() {
        const mine = stopper = new AbortController();
        last = Date.now();
        while (on && stopper === mine) {
            try {
                const r = await fetch(use.url + '?' + Date.now(), { signal: mine.signal, cache: 'no-store' });
                if (!r.ok || !r.body) throw new Error('no sound');
                const rate = Number(r.headers.get('X-Rate')) || 16000, reader = r.body.getReader();
                let carry = null;
                for (;;) {
                    const { value, done } = await reader.read();
                    if (done || stopper !== mine) break;
                    let bytes = value;
                    if (carry) { bytes = new Uint8Array(carry.length + value.length); bytes.set(carry); bytes.set(value, carry.length); carry = null; }
                    const n = bytes.length >> 1;
                    if (bytes.length & 1) carry = bytes.slice(n * 2);
                    if (n) play(new DataView(bytes.buffer, bytes.byteOffset, n * 2), n, rate);
                }
            } catch (e) {
                if (mine.signal.aborted) return;
            }
            // Cut off (the prompter restarting, the Wi-Fi dropping): again in a moment
            await new Promise(ok => setTimeout(ok, 1500));
        }
    }
    function play(view, n, rate) {
        const buffer = ctx.createBuffer(1, n, rate), out = buffer.getChannelData(0);
        let top = 0;
        for (let i = 0; i < n; i++) { out[i] = view.getInt16(i * 2, true) / 32768; top = Math.max(top, Math.abs(out[i])); }
        last = Date.now();
        loud = top >= LOUD ? loud + buffer.duration : 0;
        if (loud >= HOWL) { stop(); use.say('Listening stopped, as it was starting to howl. Use headphones, not a loudspeaker'); return; }
        const now = ctx.currentTime;
        if (at < now + 0.02 || at > now + 0.4) at = now + 0.1;
        const source = ctx.createBufferSource();
        source.buffer = buffer;
        source.connect(gain);
        source.start(at);
        at += buffer.duration;
    }
    function quiet() {      // no more sound, whether or not it is to go on later
        if (stopper) stopper.abort();
        stopper = null;
        if (gain) gain.disconnect();        // what was already on the clock too
        gain = null; loud = 0;
    }
    function sound() {
        ctx = ctx || new (window.AudioContext || window.webkitAudioContext)();
        ctx.resume().catch(() => { /* played as soon as it may */ });
        gain = ctx.createGain();
        gain.gain.setValueAtTime(0, ctx.currentTime);
        gain.gain.linearRampToValueAtTime(1, ctx.currentTime + 0.6);
        gain.connect(ctx.destination);
        run();
    }
    function start() {
        if (!(window.AudioContext || window.webkitAudioContext)) { use.say('This browser cannot play live sound'); return; }
        on = true; waiting = false;
        sound();
        clearInterval(watch);
        watch = setInterval(() => {
            const none = !!stopper && Date.now() - last > 3000;
            if (none !== waiting) { waiting = none; changed(); }
        }, 500);
        changed();
    }
    function ask(yes) {
        clearTimeout(asks);
        asking = yes;
        if (yes) asks = setTimeout(() => { asking = false; changed(); }, ASKS);
    }
    function stop() {
        ask(false);
        on = waiting = false;
        clearInterval(watch);
        quiet();
        changed();
    }
    function press() {
        if (on) { stop(); return; }
        if (!sure && !asking) { ask(true); changed(); return; }
        ask(false);
        sure = true;
        start();
    }
    // Headphones pulled out leave the loudspeaker. Browsers tell only a page of this device or one over https
    if (navigator.mediaDevices && navigator.mediaDevices.addEventListener) navigator.mediaDevices.addEventListener('devicechange', () => {
        sure = false;
        if (!on) return;
        stop();
        use.say('Listening stopped, as something was plugged in or out. Check your headphones, then press Listen again');
    });
    // Another section of Studio in front has a button of its own, and both at once would echo. It goes on when this one is back.
    // Another tab or app in front, or a phone in a pocket, stops nothing
    const really = Object.getOwnPropertyDescriptor(Document.prototype, 'hidden');
    document.addEventListener('visibilitychange', () => {
        const away = document.hidden && !really.get.call(document);
        if (on && away && stopper) { left = Date.now(); quiet(); } else if (on && !document.hidden && !stopper) {
            if (Date.now() - left > AWAY) stop(); else sound();
        }
    });
    return { press, stop, get on() { return on; }, get asking() { return asking; }, get waiting() { return waiting; } };
}
