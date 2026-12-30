/**
 * What each network device on the Pi does: the part that the Network page on the prompter's own screen (glass.js) and the
 * one on the remote share. It asks the Pi (netjobs.py), which says what a choice would change and undoes one nobody keeps.
 */
function netJobs(draw) {
    const N = { s: null, ask: null, plan: null, join: null, note: '', lost: false, sent: 0, at: 0, wait: false };
    async function call(what, body) {
        const r = await fetch('/network' + (what ? '/' + what : ''), { signal: AbortSignal.timeout(9000),
            ...(body === undefined ? {} : { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }) });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) throw Object.assign(new Error(d.error || 'The Pi said no'), { said: true });
        return d;
    }
    let loading = false;
    async function load() {
        if (loading) return;
        loading = true;
        try {
            const s = await call();
            Object.assign(N, { s, at: Date.now(), lost: false });
            if (s.phase !== 'doing') N.sent = 0;
        } catch (e) { N.lost = true; }
        loading = false;
        draw();
    }
    // One press. Whatever is wrong is said on the page
    async function press(does) {
        if (N.wait) return false;
        N.wait = true; N.note = '';
        let ok = true;
        try { await does(); } catch (e) { ok = false; N.note = e.said ? e.message : "The Pi didn't answer. Try again"; }
        N.wait = false;
        draw();
        return ok;
    }
    return {
        N, load,
        plan: ask => press(async () => { N.plan = await call('plan', ask); N.ask = ask; }),
        go: () => press(async () => { await call('try', N.ask); N.sent = Date.now(); N.ask = N.plan = null; if (N.s) N.s.phase = 'doing'; }),
        drop: () => { N.ask = N.plan = null; N.note = ''; },
        keep: () => press(async () => { await call('keep', {}); await load(); }),
        back: () => press(async () => { await call('back', {}); if (N.s) N.s.phase = 'doing'; }),
        after: on => press(async () => { await call('after', { on }); if (N.s) N.s.after = on; }),
        how: () => press(async () => { N.join = await call('join', {}); }),
        phase: () => (N.s && N.s.phase) || '',
        device: id => N.s && (N.s.devices || []).find(d => d.id === id),
        clock() { const n = Math.max(0, Math.round((N.s ? N.s.left : 0) - (Date.now() - N.at) / 1000)); return `${Math.floor(n / 60)}:${String(n % 60).padStart(2, '0')}`; },
        // What the hotspot and the internet are doing, for "Is it all working?"
        now() {
            const s = N.s || {}, hot = (s.devices || []).find(d => d.job === 'hot'), net = (s.devices || []).some(d => d.job === 'net') || (s.cable && s.cable.in);
            return { hot: hot ? (hot.joined == null ? 'On' : `${hot.joined} joined`) : 'Off', hotOk: !!hot, net: !net ? 'Off' : s.internet ? 'Working' + (s.wifi ? ', on ' + s.wifi : '') : 'Not working yet', netOk: !!net && !!s.internet };
        },
        JOBS: [['hot', 'Hotspot', 'For the cameras, tablets and phones'], ['net', 'Internet', 'For uploads and Claude'], ['off', 'Off', 'Not used']],
    };
}
