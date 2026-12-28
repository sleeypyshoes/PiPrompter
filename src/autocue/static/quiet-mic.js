/*
 * The microphone was quiet in the last read: one small card before the next, with a button that turns it up. Never during a read.
 * Drawn by the prompter and by the remote, and gone from both once it is answered on either.
 * QuietMic(host, { reading(), changed(), toast(text, level) }): set(state) a `quiet_mic` message; show() after a read; close()
 */
'use strict';
function QuietMic(host, use) {
    const card = document.createElement('div'), say = document.createElement('span');
    let up = 0, busy = false;
    card.className = 'toast warning sn-said'; card.id = 'qm-said'; card.hidden = true;
    card.setAttribute('role', 'status');
    card.append(say);
    const add = (name, words, cls, press) => {
        const b = document.createElement('button');
        b.type = 'button'; b.className = cls; b.id = 'qm-' + name; b.textContent = words;
        b.addEventListener('click', e => { e.stopPropagation(); press(); });
        card.append(b);
        return b;
    };
    const go = add('go', 'Turn it up', 'sn-main', () => ask('up'));
    add('no', 'Not now', '', () => api.close());
    add('x', '\u2715', 'sn-x', () => api.close()).setAttribute('aria-label', 'Not now');
    host.append(card);
    async function ask(what) {
        if (busy) return;
        busy = true; go.disabled = true;
        try {
            const r = await fetch('/quiet-mic', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ do: what }) });
            const d = await r.json();
            if (!r.ok) throw new Error(d.error || 'That did not work');
            if (d.turned) use.toast(`Microphone turned up ${d.turned} dB`, 'ok');
            api.set(d);
        } catch (e) { use.toast(e instanceof TypeError ? 'Could not reach the prompter' : e.message, 'error'); }
        busy = false; go.disabled = false;
    }
    const api = {
        card,
        set(d) { up = d && d.up || 0; api.show(); },
        show() {
            const was = card.hidden;
            card.hidden = !up || use.reading();
            if (up) say.textContent = `Your microphone was quiet last time. Turn it up ${up} dB before you record?`;
            if (was !== card.hidden) use.changed();
        },
        // false if it was not showing
        close() {
            if (card.hidden) return false;
            up = 0; api.show();
            ask('later');
            return true;
        },
    };
    return api;
}
