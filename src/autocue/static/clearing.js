/*
 * Clearing sessions off the prompter once Google Drive has them: the list to choose from, and the question after an upload.
 * One of each, drawn by the prompter and by the remote. What is safe is for clearing.py to say, and it looks again as it clears.
 *
 * ClearPick(box, { pre, button, toast(text, level), busy(), closed(), redrawn(id) })
 *   open(stamp)/close()   every session with anything big left; those safe are ticked, or only the one it was opened for
 *   fresh()               something about them changed
 *   isOpen()
 * ClearOffer(host, { reading(), more(), changed(), toast(text, level) }): set(offer) from the prompter; show() after a read; close()
 */
'use strict';
document.head.insertAdjacentHTML('beforeend', `<style>
    .cl-list { flex: 1; min-height: 0; overflow: hidden auto; display: flex; flex-direction: column; gap: 0.5em; padding: 0.25em; }
    .sn-card.cl-card { max-width: 52em; max-height: 100%; overflow: hidden; }
    .cl-row { flex: none; background: var(--gg-bg); border-radius: 0.5em; }
    .sn-card .cl-row > button:first-child { box-sizing: border-box; width: 100%; display: grid; grid-template-columns: 1.6em 1fr auto; gap: 0 0.6em; align-items: center; text-align: left; padding: 0.5em 0.8em; white-space: normal; }
    .cl-row .box { width: 1.2em; height: 1.2em; line-height: 1.2em; border: 2px solid currentColor; border-radius: 0.25em; text-align: center; font-size: 0.9em; }
    .cl-row button.on .box { background: var(--gg-accent); border-color: var(--gg-accent); color: var(--gg-on-accent); }
    .cl-row button:disabled .box { visibility: hidden; }
    .sn-card .cl-row > button:first-child:disabled { opacity: 1; }
    .cl-row .n { min-width: 0; overflow-wrap: anywhere; } .cl-row .n small { display: block; font-size: 0.85em; font-weight: 400; color: var(--gg-muted); }
    .cl-row .n small.ok { color: var(--gg-ok); } .cl-row .n small.bad { color: var(--gg-text); }
    #cl-said > span { -webkit-line-clamp: 6; }
    .cl-more { padding: 0 0.8em 0.7em 3em; font-size: 0.9em; color: var(--gg-muted); overflow-wrap: anywhere; } .cl-more button { margin-top: 0.5em; }
</style>`);
const clSize = b => (b >= 1e9 ? (b / 1e9).toFixed(b >= 1e10 ? 0 : 1) + ' GB' : Math.max(1, Math.round(b / 1e6)) + ' MB');
const clSome = n => n + ' session' + (n === 1 ? '' : 's');
async function clAsk(body) {
    let r, d;
    try {
        r = await fetch('/clearing', body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : { cache: 'no-store' });
        d = await r.json();
    } catch (e) { throw new Error('Could not reach the prompter'); }
    if (!r.ok) throw new Error(d.error || 'That did not work');
    return d;
}
// What came of a clearing, in a line: [the words, the level]
function clSaid(d) {
    const why = d.kept.map(k => `${k.name}: ${k.why}`).join('. ');
    if (d.binned) return [`${clSome(d.binned)} in the recycle bin.` + (d.freed ? ` ${clSize(d.freed)} freed on the other drive.` : '') + (d.kept.length ? ` Not deleted: ${why}` : ' Delete permanently in Studio to free the space now.'), d.kept.length ? 'warning' : 'ok'];
    if (!d.kept.length) return [`Cleared. ${clSize(d.freed)} freed. Google Drive still has everything.`, 'ok'];
    return [(d.cleared ? `${clSome(d.cleared)} cleared, ${clSize(d.freed)} freed. ` : '') + `Not cleared: ${why}`, 'warning'];
}

function ClearPick(box, use) {
    box.classList.add('sn-pop');
    const esc = s => String(s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
    const id = name => use.pre + '-' + name, key = s => s.place + '|' + s.stamp;
    const WORKING = ['waiting', 'checking', 'sending', 'clearing'];
    let open = false, now = null, only = null, picked = new Map(), clearing = false, timer = null, html = '', trouble = '';
    const ticked = s => s.state === 'safe' && (picked.has(key(s)) ? picked.get(key(s)) : !only || only === s.stamp);
    const percent = s => (s.progress ? ' ' + Math.round(s.progress * 100) + '%' : '');
    function says(s) {
        if (s.state === 'safe') return ['ok', 'Everything is on Google Drive. Safe to delete here'];
        if (s.state === 'waiting') return ['', 'Waiting to be checked'];
        if (s.state === 'checking') return ['', 'Checking against Google Drive' + percent(s)];
        if (s.state === 'sending') return ['', 'Sending to Google Drive' + percent(s)];
        if (s.state === 'clearing') return ['', 'Deleting'];
        return ['bad', 'Not safe to delete yet. ' + (s.why || (s.sent ? 'Not checked' : 'It has not been sent to Google Drive'))];
    }
    function row(s, i) {
        const [cls, say] = says(s), on = ticked(s), missing = s.state === 'not' ? s.missing : [];
        const day = new Date(s.stamp.slice(0, 10) + 'T12:00').toLocaleDateString('en-GB', { weekday: 'short', day: 'numeric', month: 'short' }) + ' ' + s.stamp.slice(11, 16).replace('-', ':');
        const more = (missing.length ? `<div>Not there: ${missing.slice(0, 3).map(esc).join(', ')}${missing.length > 3 ? ` and ${missing.length - 3} more` : ''}</div>` : '') +
            (s.state === 'safe' && s.notes.length ? `<div>${s.notes.map(esc).join('. ')}</div>` : '') +
            (s.state === 'not' && s.sendable ? `<button type="button" class="${use.button}" id="${id('send-' + i)}" data-cl="send" data-i="${i}">Send what is missing</button>` : '');
        return `<div class="cl-row"><button type="button" class="${use.button}${on ? ' on' : ''}" id="${id('row-' + s.stamp)}" data-cl="tick" data-i="${i}" role="checkbox" aria-checked="${on}"${s.state === 'safe' && !clearing ? '' : ' disabled'}>` +
            `<span class="box">${on ? '✓' : ''}</span><span class="n">${esc(s.name)}<small>${day}${now.places > 1 ? ' · ' + esc(s.where) : ''}</small><small class="${cls}">${esc(say)}</small></span><b>${clSize(s.bytes)}</b></button>` +
            (more ? `<div class="cl-more">${more}</div>` : '') + '</div>';
    }
    const its = () => now.shoots.filter(ticked);
    function draw() {
        if (!open) return;
        const all = now ? now.shoots : [], go = now ? its() : [], bytes = go.reduce((n, s) => n + s.bytes, 0), busy = use.busy();
        const some = all.some(s => WORKING.includes(s.state));
        const note = busy ? 'Stop the prompter first.' : trouble || (!now ? 'Looking.' : !now.drive ? 'Google Drive is not set up, so nothing can be checked.'
            : !all.length ? 'Nothing to clear. No session has camera clips or sound left on the prompter.'
            : 'They go in the recycle bin, and can be restored from there. Nothing is removed from Google Drive.');
        const out = `<div class="sn-card cl-card" role="dialog" aria-modal="true" aria-labelledby="${id('title')}">` +
            `<div class="sn-top"><b id="${id('title')}">Clear space</b><button type="button" class="${use.button}" id="${id('close')}" data-cl="close">Close</button></div>` +
            (all.length ? `<div class="cl-list" id="${id('list')}">${all.map(row).join('')}</div>` : '') +
            `<p class="sn-say" role="status">${esc(note)}</p>` +
            (all.length ? `<div class="sn-acts"><button type="button" class="${use.button} sn-go" id="${id('go')}" data-cl="go"${go.length && !clearing && !busy ? '' : ' disabled'}>` +
                (clearing ? 'Deleting' : go.length ? `Delete ${clSome(go.length)}, ${clSize(bytes)}` : some ? 'Checking' : 'Nothing chosen') + '</button>' +
                `<button type="button" class="${use.button}" id="${id('again')}" data-cl="again"${some || clearing || busy ? ' disabled' : ''}>Check again</button></div>` : '') + '</div>';
        if (out === html) return;
        const at = box.contains(document.activeElement) ? document.activeElement.id : '', list = document.getElementById(id('list')), top = list ? list.scrollTop : 0;
        const pad = box.querySelector('.pad-focus');
        box.innerHTML = html = out;
        if (document.getElementById(id('list'))) document.getElementById(id('list')).scrollTop = top;
        const back = at && document.getElementById(at);
        if (back && !back.disabled) back.focus({ preventScroll: true });
        if (use.redrawn) use.redrawn(pad ? pad.id : '');
    }
    function take(d) {
        d.shoots.sort((a, b) => (b.state === 'safe') - (a.state === 'safe') || (b.sent - a.sent) || (a.stamp < b.stamp ? 1 : -1));
        d.places = new Set(d.shoots.map(s => s.place)).size;
        if (only) d.shoots.sort((a, b) => (b.stamp === only) - (a.stamp === only));
        now = d; trouble = '';
        draw();
    }
    function look(soon) {
        clearTimeout(timer);
        if (!open) return;
        timer = setTimeout(async () => {
            if (!clearing) { try { const d = await clAsk(); if (open && !clearing) take(d); } catch (e) { trouble = e.message + '.'; draw(); } }
            look();
        }, soon ? 150 : now && now.shoots.some(s => WORKING.includes(s.state)) ? 1000 : 5000);
    }
    async function ask(body) {
        try { const d = await clAsk(body); if (open) { take(d); look(true); } return d; }
        catch (e) { use.toast(e.message, 'error'); return null; }
    }
    box.addEventListener('click', async e => {
        const b = e.target.closest('button[data-cl]');
        if (!b) { if (e.target === box) api.close(); return; }
        const s = now && now.shoots[+b.dataset.i], what = b.dataset.cl;
        if (what === 'close') api.close();
        else if (what === 'tick') { picked.set(key(s), !ticked(s)); draw(); }
        else if (what === 'send') ask({ do: 'send', shoots: [{ place: s.place, stamp: s.stamp }] });
        else if (what === 'again') ask({ do: 'check', shoots: now.shoots.filter(x => x.sent).map(x => ({ place: x.place, stamp: x.stamp })) });
        else if (what === 'go' && !clearing) {
            const shoots = its().map(x => ({ place: x.place, stamp: x.stamp }));
            if (!shoots.length) return;
            clearing = true; draw();
            const d = await ask({ do: 'clear', shoots });
            clearing = false; draw();
            if (d) use.toast(...clSaid(d));
        }
    });
    const api = {
        isOpen: () => open,
        async open(stamp) {
            open = true; now = null; html = ''; trouble = ''; only = stamp || null; picked = new Map();
            box.hidden = false;
            draw();
            if (use.opened) use.opened();
            document.getElementById(id('close')).focus({ preventScroll: true });
            const d = await ask({ do: 'check' });
            if (!d && open) { try { take(await clAsk()); } catch (e) { trouble = e.message + '.'; draw(); } }
            look();
        },
        close() {
            if (!open) return;
            open = false; clearTimeout(timer);
            box.hidden = true; box.innerHTML = html = '';
            use.closed();
        },
        fresh() { if (open) look(true); },
    };
    return api;
}

/*
 * "Everything's uploaded. Clear it off the prompter?" Asked once, when a session has been sent and every file was found on
 * Google Drive. Never during a read. "Not now" is an answer on every screen; it stays in the list to clear at any time.
 */
function ClearOffer(host, use) {
    const card = document.createElement('div'), say = document.createElement('span'), btns = {};
    let offer = { stamps: [], names: [], bytes: 0 }, busy = false;
    card.className = 'toast ok sn-said'; card.id = 'cl-said'; card.hidden = true;
    card.setAttribute('role', 'status');
    card.append(say);
    const add = (name, words, cls, press) => {
        const b = btns[name] = document.createElement('button');
        b.type = 'button'; b.className = cls; b.id = 'cl-said-' + name; b.textContent = words;
        b.addEventListener('click', e => { e.stopPropagation(); press(); });
        card.append(b);
    };
    add('go', 'Delete it', 'sn-main', async () => {
        if (busy) return;
        busy = true; api.show();
        const shoots = offer.stamps.map(stamp => ({ stamp }));
        try { use.toast(...clSaid(await clAsk({ do: 'clear', shoots }))); } catch (e) { use.toast(e.message, 'error'); }
        busy = false; api.show();
    });
    add('no', 'Not now', '', () => api.close());
    add('x', '\u2715', 'sn-x', () => api.close());
    btns.x.setAttribute('aria-label', 'Not now');
    host.append(card);
    const api = {
        card,
        set(d) { offer = d && Array.isArray(d.stamps) ? d : { stamps: [], names: [], bytes: 0 }; api.show(); },
        show() {
            const n = offer.stamps.length, was = card.hidden;
            card.hidden = !(busy || (n && !use.reading()));
            if (busy) say.textContent = 'Putting it in the recycle bin.';
            else if (n) say.textContent = `Everything's uploaded: ${n > 1 ? clSome(n) : offer.names[0]}. ${n > 1 ? 'They are' : "It's"} safe on Google Drive. Delete ${n > 1 ? 'them' : 'it'} from the prompter? ${n > 1 ? 'They go' : 'It goes'} in the recycle bin first (${clSize(offer.bytes)}).`;
            btns.go.textContent = n > 1 ? 'Delete them' : 'Delete it';
            Object.values(btns).forEach(b => { b.disabled = busy; });
            if (was !== card.hidden || n) use.changed();
        },
        // false if it was not showing
        close() {
            if (card.hidden || busy) return false;
            offer = { stamps: [], names: [], bytes: 0 };
            api.show();
            use.changed();
            clAsk({ do: 'later' }).catch(() => { /* asked again another time */ });
            return true;
        },
    };
    return api;
}
