// Software update, on the glass and on the remote: what runs, what is new, and the buttons. Both pages fill the same
// places (data-up="..."), so the two always say the same. The prompter decides everything: a button here only asks.
'use strict';
const SoftwareUpdate = (() => {
    const NAMES = { piprompter: 'PiPrompter', multicam: 'multicam' };
    const WORK = { downloading: 'Downloading', installing: 'Installing. The prompter can still be used', restarting: 'Restarting. This takes about a minute' };
    let at = null, here = false, tell = () => {}, changed = () => {}, armed = '', timer = null, asking = false, more = false, first = '';

    const el = name => document.querySelector(`[data-up="${name}"]`);
    const names = pair => Object.entries(pair).map(([app, v]) => `${NAMES[app] || app} ${v}`).join(' and ');
    const working = () => !!at && ['downloading', 'installing', 'restarting'].includes(at.phase);

    function text(name, words, bad) {
        const e = el(name);
        e.textContent = words || '';
        e.hidden = !words;
        e.classList.toggle('bad', !!bad);
    }
    function button(name, label, show, off) {
        const e = el(name);
        e.hidden = !show;
        e.disabled = !!off;
        e.textContent = armed === name ? 'Press again to confirm' : label;
        e.classList.toggle('armed', armed === name);
    }
    function ago(t) {
        const m = Math.max(0, Math.round((Date.now() / 1000 - t) / 60));
        return m < 1 ? 'just now' : m < 60 ? `${m} min ago` : m < 1440 ? `${Math.round(m / 60)} h ago` : `${Math.round(m / 1440)} days ago`;
    }
    function render() {
        if (!at) return;
        const offer = at.offer, back = Object.keys(at.back || {}).length > 0, busy = working();
        const why = !at.ready ? 'This prompter isn’t set up to update itself yet.'
            : !here ? 'Updates can only be started on the prompter’s own network.' : '';
        text('now', names(at.running));
        text('state', busy ? WORK[at.phase] : at.phase === 'checking' ? 'Checking…'
            : offer ? `New: ${names(offer.versions)}` : at.checked && !at.problem ? `Up to date. Checked ${ago(at.checked)}` : '');
        el('bar').hidden = at.phase !== 'downloading';
        el('bar').firstElementChild.style.width = Math.round(at.progress * 100) + '%';
        const notes = offer && !busy ? offer.notes : '', short = notes.split('\n')[0];
        text('notes', more ? notes : short);
        el('more').hidden = !notes || (notes === short && !el('links'));
        el('more').textContent = more ? 'Less' : 'More';
        const links = el('links');      // the remote's only: the glass has nowhere to go back from another page
        if (links) {
            links.hidden = !(more && offer && !busy);
            links.replaceChildren(...Object.entries(offer ? offer.pages : {}).map(([app, url]) => {
                const a = document.createElement('a');
                a.textContent = `${NAMES[app] || app} on GitHub`;
                if (url.startsWith('https://github.com/')) a.href = url;
                a.target = '_blank';
                a.rel = 'noopener noreferrer';
                return a;
            }));
        }
        text('last', at.last ? at.last.message : '', at.last && !at.last.ok);
        el('seen').hidden = !at.last || !here;
        text('problem', at.problem, true);
        text('sony', at.sony ? 'The Sony camera helper needs building again for this multicam. Until then the A7 IV may not connect.' : '', true);
        text('why', why || ((offer || back) && !busy && at.why_not ? `Not now: ${at.why_not}.` : ''));
        const can = at.ready && here && !busy;
        button('check', 'Check now', can, at.phase || asking);
        button('install', 'Update', can && !!offer, at.why_not || at.phase || asking);
        button('back', `Switch back to ${names(at.back || {})}`, can && back, at.why_not || at.phase || asking);
        text('confirm', armed ? 'The prompter restarts, and the screen goes dark for up to a minute. If the new version doesn’t start, it goes back by itself.' : '');
        changed({ offer: !!offer && !busy && at.ready, working: busy, failed: !!(at.last && !at.last.ok),
            current: at.ready && !!at.checked && !offer && !at.problem });
    }
    function disarm() { armed = ''; clearTimeout(timer); }

    async function ask(what, body) {
        asking = true;
        render();
        try {
            const r = await fetch('/updates/' + what, {
                method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
            const d = await r.json().catch(() => ({}));
            if (r.ok) see(d); else tell(d.error || 'That didn’t work');
        } catch (e) { tell('Could not reach the prompter'); }
        asking = false;
        render();
    }
    function press(name) {
        if (name === 'more') { more = !more; return render(); }
        if (name === 'check' || name === 'seen') { disarm(); return ask(name); }
        if (armed !== name) {
            disarm();
            armed = name;
            timer = setTimeout(() => { disarm(); render(); }, 6000);
            return render();
        }
        disarm();
        // Only the number of the update that was on the screen: the prompter has the rest
        return name === 'install' ? at.offer && ask('install', { number: at.offer.number }) : ask('back');
    }
    function see(d) {
        if (!d || !d.running) return;
        if (at && at.offer && (!d.offer || d.offer.number !== at.offer.number)) { disarm(); more = false; }
        at = d;
        if ('here' in d) here = d.here;
        render();
    }
    function refresh() { return fetch('/updates').then(r => r.json()).then(see).catch(() => {}); }
    // A page left open over an update belongs to the version before: get the new one
    function version(v) {
        if (first && v && v !== first) location.reload();
        first = first || v || '';
        refresh();
    }
    function start(options) {
        tell = options.tell;
        changed = options.changed || changed;
        ['check', 'install', 'back', 'more', 'seen'].forEach(n => el(n).addEventListener('click', () => press(n)));
        refresh();
        setInterval(refresh, 60000);        // "why not now" changes with what the prompter is doing
    }
    return { start, see, version, refresh };
})();
