/*
 * Letting a phone or computer in to the PiPrompter and its cameras. The card in the corner is the same on the prompter's own screen and on the
 * remote, and is only ever sent to those that may answer it (camera_access.py).
 *
 * CameraAccess({ busy(), toast(text, level), place(), changed(), next() })       next, if given: another device's request is on the card
 *   state(d)         a `camera_access` message
 *   studio(d)        a `studio_asks` message: what an AI connected in Studio wants a yes for. It uses the same card, and comes first
 *   post(body)       asks the prompter; the answer, or { error }
 *
 * The names are typed by other people: always set as text. No device's card is shown while busy(): it waits for the read to end.
 * An AI's question is, as it is about what goes on now, and the person has just asked for it.
 */
'use strict';
function CameraAccess(use) {
    let devices = [], ais = [], shown = '', since = 0, sending = false;
    const box = document.getElementById('cam-ask'), say = box.querySelector('span'), [yes, no] = box.querySelectorAll('button');
    async function post(body, to = '/camera-access') {
        try {
            const r = await fetch(to, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
            return await r.json();
        } catch (e) { return { error: 'Could not reach the prompter' }; }
    }
    const allow = yes.textContent, later = no.textContent;
    const now = () => ais.concat(use.busy() ? [] : devices);
    function draw() {
        const asks = now(), a = asks[0], is = a ? a.id : '';
        if (is !== shown) since = Date.now();
        const next = is && is !== shown;
        shown = is;
        box.hidden = !a;
        // The number first: it is what tells a person that this is the device they are holding
        if (a && a.what) say.textContent = `${a.by} wants to ${a.what}.` + (a.note ? ' ' + a.note : '') + (asks.length > 1 ? ` ${asks.length - 1} more after this.` : '');
        else if (a) say.textContent = `${a.number}: “${a.name}” asks to ${a.phone ? 'follow the script on its camera screen' : a.all ? 'come in' : 'use the cameras'}.` + (asks.length > 1 ? ` ${asks.length - 1} more after this.` : '');
        yes.textContent = a && a.what ? 'Yes' : allow;
        no.textContent = a && a.what ? 'No' : later;
        use.place();
        if (next && use.next) use.next();
    }
    async function answer(what) {
        // A card that has just taken another's place isn't answered by the press meant for that one
        if (!shown || sending || Date.now() - since < 700) return;
        sending = true;
        const id = shown, ai = ais.some(a => a.id === id);
        const d = await (ai ? post({ id, yes: what === 'allow' }, '/assist/answer') : post({ do: what, id }));
        sending = false;
        if (d.error) use.toast(d.error, 'warning');
        devices = devices.filter(a => a.id !== id);
        ais = ais.filter(a => a.id !== id);
        draw();
        use.changed();
    }
    yes.addEventListener('click', e => { e.stopPropagation(); answer('allow'); });
    no.addEventListener('click', e => { e.stopPropagation(); answer('decline'); });
    setInterval(() => { if ((now()[0] || { id: '' }).id !== shown) draw(); }, 250);
    return {
        post,
        state(d) { devices = Array.isArray(d.asks) ? d.asks : []; draw(); use.changed(); },
        studio(d) { ais = !window.IN_STUDIO && Array.isArray(d.asks) ? d.asks : []; draw(); },      // inside Studio's page, that asks it itself
    };
}
// The prompter has gone from this page: a device that was removed is shown the asking page, instead of trying for ever
async function stillIn() {
    try {
        const r = await fetch('/camera-access', { cache: 'no-store' });
        if (r.ok && (await r.json()).shut === true) location.reload();
    } catch (e) { /* it is restarting */ }
}
// What a browser calls itself, for the person who is asked
function deviceName() {
    const ua = navigator.userAgent, touch = navigator.maxTouchPoints > 1;
    if (/GorillagearTV\/|\bAFT[A-Z0-9]+\b|\bGoogle TV\b|\bAndroid TV\b|SMART-TV|Web0S/.test(ua)) return 'TV';
    if (/iPhone/.test(ua)) return 'iPhone';
    if (/iPad/.test(ua) || /Macintosh/.test(ua) && touch) return 'iPad';
    const model = /Android [\d.]+; ([^);]{2,40}?)(?: Build|\)|;)/.exec(ua);
    if (/Android/.test(ua)) return model && model[1] !== 'K' ? model[1] : /Mobile/.test(ua) ? 'Android phone' : 'Android tablet';
    return /Windows/.test(ua) ? 'Windows computer' : /Macintosh/.test(ua) ? 'Mac' : /CrOS/.test(ua) ? 'Chromebook' : /Linux/.test(ua) ? 'Linux computer' : 'A device';
}
