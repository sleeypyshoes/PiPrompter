/**
 * Studio on the prompter's own screen: Home, the projects and their parts, and what comes after a recording, for a
 * controller and a mirror (29 Dec 2026: Home there led to Studio's own page, which has neither, and nothing led back).
 *
 * Only on a machine whose one screen is the prompter's (server.py puts data-glass on the page). It takes the place of the
 * ready screen and stands on it: the projects, the reads, the microphone and the cameras are index.html's, which this uses.
 */
function Glass(root, hint, up) {
    const S = { page: 'home', pid: '', part: '', at: '', want: null, began: null, note: '', loose: false, kind: '', live: false, back: false, dev: '' };
    const PIC = { home: 0, projects: 1, prompter: 3, cameras: 4, settings: 8, warn: 16, recording: 24 }, byId = id => document.getElementById(id);
    const px = (name, k) => `<span class="gl-px" style="--x: ${PIC[name]}; --k: ${k}" aria-hidden="true"></span>`;
    const TICK = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12.5l4.5 4.5L19 7.5"/></svg>';
    const tick = on => `<span class="gl-ck${on ? ' y' : ''}">${on ? TICK : ''}</span>`;
    const head = (pic, title, more) => `<div class="gl-hd">${px(pic, 3.75)}<h1>${escapeHtml(title)}</h1>${more || ''}</div>`;
    const btn = (id, does, words, cls, off) => `<button type="button" id="gl-${id}" data-gl="${does}" class="${cls || ''}"${off ? ' disabled' : ''}>${words}</button>`;
    let drawn = null, hinted = null, first = true;

    // ------------------------------------------------------------ what there is
    const reads = x => x.kind !== 'interview';           // an interview is started from Studio, with its guest
    const listed = () => pj.projects.filter(p => !p.archived).sort((a, b) => (b.id === pj.current) - (a.id === pj.current) || (b.made || 0) - (a.made || 0));
    const todo = (pid, but) => ptOf(pid).find(x => reads(x) && !x.recordings && x.id !== but);
    const next = () => { for (const p of listed()) { const x = todo(p.id); if (x) return { p, x }; } return null; };
    const part = () => ptGet(S.pid, S.part);
    const fits = x => !!x && !!x.script && refKey(standby.loaded) === refKey(x.script) && !!(scriptHtml && totalWords);
    // What a recording begun now would hold
    function what(x) {
        const n = standby.mode === 'audio' || (x && x.kind === 'voiceover') || standby.backend === 'off' || standby.engineUp === false ? 0 : standby.cameras.filter(c => c.connected !== false).length;
        return n ? `Sound and ${n} camera${n === 1 ? '' : 's'}` : 'Sound only';
    }
    function state(x, say) {
        const ready = byId('sb-ready').textContent, bad = ready.startsWith('Check');
        return `<span class="${bad ? 'bad' : 'm'}"><span class="gl-dot${bad ? ' bad' : ''}"></span>${escapeHtml(bad ? ready : say || what(x))}</span>`;
    }

    // The Pi's network devices (network.js)
    const net = netJobs(() => netDraw()), NETS = ['net', 'netdev', 'netwifi', 'netask', 'nettry', 'netjoin'], onNet = () => NETS.includes(S.page);
    const row = (id, does, name, more, data) => `<button type="button" class="gl-row" id="gl-${id}" data-gl="${does}"${data ? ` data-id="${escapeHtml(data)}"` : ''}>${name}${more}</button>`;
    const said = t => t ? `<p class="m" role="status">${escapeHtml(t)}</p>` : '';
    const netTop = () => net.phase() === 'try' ? 'Network, keep the change?' : (net.N.s.devices || []).some(d => d.job === 'hot') ? 'Network, hotspot on' : 'Network, hotspot off';

    // --------------------------------------------------------------- the pages
    const PAGES = {
        home() {
            const n = next(), script = scriptHtml && totalWords ? standbyTitle() || 'Untitled script' : '';
            const wide = n ? ['next', 'Next to record, in ' + n.p.name, n.x.name, 'Open'] : script ? ['script', 'The script that is open', script, 'Open'] : ['scripts', 'Nothing left to record', 'Choose a script', 'Choose'];
            return head('home', 'Studio', state(null, 'Ready') + (net.N.s && net.N.s.available ? btn('net', 'net', netTop()) : '') + btn('how', 'how', escapeHtml(showMe.label())) + btn('settings', 'settings', 'Settings')) +
                `<button type="button" id="gl-next" class="gl-next" data-gl="${wide[0]}">${px('prompter', 6.25)}<span><i>${escapeHtml(wide[1])}</i><b>${escapeHtml(wide[2])}</b></span><span class="do">${wide[3]}</span></button>` +
                '<div class="gl-tiles">' + [['projects', 'projects', 'Projects', 'Pick what to record'], ['kit', 'cameras', 'Mic and cameras', what()], ['last', 'recording', 'Last recording', [byId('sb-last').textContent, byId('sb-last-more').textContent].filter(Boolean).join(', ')]]
                    .map(([to, pic, name, say]) => `<button type="button" id="gl-${to}" class="gl-tile" data-gl="${to}">${px(pic, 5)}<b>${name}</b><i>${escapeHtml(say)}</i></button>`).join('') + '</div>';
        },
        projects() {
            const rows = listed().map(p => {
                const its = ptOf(p.id).filter(reads), n = its.filter(x => x.recordings).length, all = its.length > 0 && n === its.length;
                return `<button type="button" class="gl-row" id="gl-p-${escapeHtml(p.id)}" data-gl="project" data-id="${escapeHtml(p.id)}">${tick(all)}<b>${escapeHtml(p.name)}</b><i class="${all ? 'ok' : ''}">${all ? 'All recorded' : its.length ? `${n} of ${its.length} recorded` : p.parts ? 'No parts yet' : pjCount(p.id)}</i></button>`;
            }).join('');
            return head('projects', 'Projects') + `<div id="gl-list">${rows}<button type="button" class="gl-row" id="gl-scripts" data-gl="scripts"><b>Scripts</b><i>Every script, and new projects</i></button></div>`;
        },
        project() {
            const p = pjGet(S.pid), its = ptOf(S.pid);
            const rows = its.map((x, i) => {
                const done = !!x.recordings, say = done ? 'Recorded' : !reads(x) ? 'Interview' : x.kind === 'freestyle' ? 'Freestyle' : x.script ? 'Script ready' : 'No script';
                return `<button type="button" class="gl-row" id="gl-x-${escapeHtml(x.id)}" data-gl="record" data-id="${escapeHtml(x.id)}">${tick(done)}<b>${i + 1}. ${escapeHtml(x.name)}</b><i class="${done ? 'ok' : ''}">${say}</i><span class="act">${!reads(x) ? '' : done ? 'Again' : 'Record'}</span></button>`;
            }).join('');
            return head('projects', p ? p.name : 'That project has gone') + `<div id="gl-list">${rows}<button type="button" class="gl-row" id="gl-more" data-gl="more"><b>${its.length ? 'Change scripts, or add a part' : 'Its scripts and parts'}</b></button></div>`;
        },
        kit() {
            const audio = standby.mode === 'audio', s = settings || {}, flip = !!(s.mirrorHorizontal || s.mirrorVertical);
            const seg = (a, b, one) => `<span class="gl-seg"><span class="${one ? 'y' : ''}">${a}</span><span class="${one ? '' : 'y'}">${b}</span></span>`;
            const dot = id => `<span class="gl-dot ${byId(id).className.replace('sb-dot', '').trim()}"></span>`;
            return head('cameras', 'Mic and cameras') + '<div id="gl-list">' +
                `<button type="button" class="gl-row" id="gl-mode" data-gl="mode"><b>Record</b>${seg('Sound and cameras', 'Sound only', !audio)}</button>` +
                `<button type="button" class="gl-row" id="gl-mic" data-gl="mic"><b>Microphone</b><i>${dot('sb-mic-dot')}${escapeHtml(byId('sb-mic').textContent)}</i><span class="st-level" id="gl-level"><i></i></span></button>` +
                `<button type="button" class="gl-row" id="gl-cams" data-gl="cams"><b>Cameras</b><i>${dot('sb-cam-dot')}${escapeHtml(byId('sb-cam').textContent)}</i></button>` +
                `<button type="button" class="gl-row" id="gl-flip" data-gl="flip"><b>Flip this screen for the glass</b>${seg('On', 'Off', flip)}</button></div>` +
                '<p class="m">Flip turns everything on this screen, the menus as well as the script.</p>';
        },
        net() {
            const s = net.N.s, h = head('settings', 'Network');
            if (!s) return h + `<div class="gl-read"><p class="m">${net.N.lost ? "The network couldn't be read" : 'Looking…'}</p></div>`;
            if (s.phase === 'doing') return head('settings', 'Changing it now') + '<div class="gl-read"><p>This takes up to a minute. Whatever is on the hotspot should join again by itself.</p></div>';
            const cable = `<div class="gl-row"><b>Network cable</b><i>${escapeHtml(s.cable.say)}</i></div>`, devs = s.devices.map(d => row('d-' + d.id, 'netdev', `<b>${escapeHtml(d.name)}</b>`, `<i>${escapeHtml(d.say)}</i>`, d.id)).join('');
            if (s.missing) return h + `<div class="gl-rows"><div class="gl-row"><b>USB Wi-Fi adapter</b><i class="bad">Not plugged in</i></div>${devs.replace(/<button/g, '<div').replace(/button>/g, 'div>')}</div>` +
                `<div class="gl-say"><p class="bad">The adapter came out, so the hotspot has stopped.</p><p>Plug it back in and the hotspot comes back by itself. Or run the hotspot on the Pi's own Wi-Fi, with no internet.</p>${said(net.N.note)}</div>` +
                `<div class="gl-go">${btn('own', 'netown', "Use the Pi's own Wi-Fi", 'p', !net.device('own'))}${btn('again', 'netagain', "I've plugged it back in")}</div>`;
            const both = net.device('usb') && net.device('own');
            return h + '<div id="gl-list" class="gl-tight">' + devs + cable +
                (both ? row('after', 'netafter', '<b>When clips are copied, upload on the adapter</b>', `<span class="gl-seg"><span class="${s.after ? 'y' : ''}">On</span><span class="${s.after ? '' : 'y'}">Off</span></span>`) : '') +
                (s.hotspot.on ? row('join', 'netjoin', '<b>How to join the hotspot</b>', `<i>${escapeHtml(s.hotspot.name)}</i>`) : '') + '</div>' + said(net.N.note || s.busy || s.clash || s.note);
        },
        netdev() {
            const d = net.device(S.dev), s = net.N.s;
            if (!d) return head('settings', 'That device is out') + '<div class="gl-read"><p>Plug it in again to choose what it does.</p></div>';
            return head('settings', d.name) + `<p class="m">${d.job === 'spare' ? escapeHtml(d.say) + ', as a second way to reach the Pi. ' : ''}What should it do?</p><div id="gl-list" class="gl-tight">` +
                net.JOBS.map(([job, name, say]) => row('j-' + job, 'netjob', tick(d.job === job) + `<b>${name}</b>`, `<i>${say}</i>`, job)).join('') +
                (d.job === 'hot' ? row('band', 'netband', '<b>Band</b>', `<span class="gl-seg"><span class="${s.band === '5' ? '' : 'y'}">2.4 GHz, every camera</span><span class="${s.band === '5' ? 'y' : ''}">5 GHz, faster</span></span>`) : '') +
                (d.job === 'net' ? row('wifi', 'netwifi', '<b>Which Wi-Fi</b>', `<i>${escapeHtml(s.wifi || 'None')}</i>`) : '') + '</div>' + said(net.N.note || s.busy);
        },
        netwifi() {
            const s = net.N.s;
            return head('settings', 'Which Wi-Fi') + '<div id="gl-list" class="gl-tight">' + s.saved.map((name, i) => row('w-' + i, 'netuse', tick(name === s.wifi) + `<b>${escapeHtml(name)}</b>`, `<i>${name === s.wifi ? 'On it now' : 'Saved'}</i>`, name)).join('') +
                '</div>' + said(net.N.note || 'For another one, type its password on the remote once, and it stays saved.');
        },
        netask() {
            const p = net.N.plan;
            return head('warn', p.title) + '<div class="gl-rows">' + p.changes.map(c => `<div class="gl-row"><b>${escapeHtml(c.name)}</b><i>${escapeHtml(c.was)} now</i><span class="act">${escapeHtml(c.to)}</span></div>`).join('') +
                '</div><div class="gl-say">' + p.warnings.map(w => `<p class="${w.bad ? 'bad' : ''}">${escapeHtml(w.text)}</p>`).join('') + said(net.N.note || p.why) + '</div>' +
                `<div class="gl-go">${btn('do', 'netgo', 'Change it', 'p', !p.allowed || !!p.why)}${btn('leave', 'back', 'Leave it as it is')}</div>`;
        },
        nettry() {
            const n = net.now(), line = (name, ok, say) => `<div class="gl-row"><b>${name}</b><i class="${ok ? 'ok' : ''}">${escapeHtml(say)}</i></div>`;
            return head('settings', 'Is it all working?') + `<div class="gl-rows">${line('Hotspot', n.hotOk, n.hot)}${line('Internet', n.netOk, n.net)}</div>` +
                `<div class="gl-read"><p>It goes back to how it was in <span id="gl-left"></span>, unless you press Keep it.</p>${said(net.N.note || net.N.s.clash)}</div>` +
                `<div class="gl-go">${btn('keep', 'netkeep', 'Keep it', 'p')}${btn('undo', 'netback', 'Go back')}</div>`;
        },
        netjoin() {
            const j = net.N.join;
            return head('settings', 'Join the hotspot') + `<div class="gl-fact"><span>Wi-Fi name</span><b>${escapeHtml(j.name)}</b><span>Password</span><b>${escapeHtml(j.password || "The one you gave it (it can't be read here)")}</b>` +
                `<span>Then open</span><b>http://${escapeHtml(j.address)}:8000/remote</b></div><div class="gl-go">${btn('done', 'back', 'Done', 'p')}</div>`;
        },
        ready() {
            const x = part(), wait = !!S.want, talk = x && (!x.script || S.note);
            const say = wait ? 'Getting it ready…' : S.note || (!x || x.script ? '' : x.kind === 'freestyle' ? 'Nothing to read for this part. Press Start and talk.' : 'No script for this part. Press Start and talk.');
            return head('prompter', x ? x.name : standbyTitle() || 'Ready', state(x)) + `<div class="gl-read"><p class="m">${escapeHtml(say)}</p></div>` +
                `<div class="gl-go">${btn('start', talk ? 'talk' : 'read', 'Start', 'p', wait)}${btn('back', 'back', x ? 'Back to the project' : 'Home')}</div>`;
        },
        reading() {
            return `<div class="gl-hd"><span class="gl-dot rec"></span><h1>Recording</h1><span class="m" id="gl-time"></span></div>` +
                `<div class="gl-read"><p>${escapeHtml(S.began ? S.began.name : '')}</p></div><div class="gl-go">${btn('stop', 'stop', 'Stop', 'r')}</div>`;
        },
        stopped() {
            const b = S.began || { name: 'Your recording', what: '', was: 0 }, x = ptGet(b.pid, b.part), p = pjGet(b.pid);
            const more = x ? todo(b.pid, b.part) : null, redo = retakes.running ? 0 : retakes.of || 0;
            const saved = x && x.recordings > b.was, n = b.was + 1, sound = b.what ? b.what[0].toLowerCase() + b.what.slice(1) : '';
            const said = !x ? `<p>It holds ${sound}.</p><p class="m">You can put it in a project later, in Studio.</p>`
                : `<p>${saved ? '<span class="gl-dot"></span>' : ''}Take ${n}${saved ? ' is saved' : ''}: ${sound}.</p><p class="m">${b.loose ? `Studio wasn't answering, so put it in ${escapeHtml(p.name)} yourself later.` : saved ? `It has its tick in ${escapeHtml(p.name)}.` : `It gets its tick in ${escapeHtml(p.name)} once Studio has it.`}</p>`;
            // Neither the microphone nor a camera ever ran: that is not a recording, and is not called one
            if (b.kept === false && !saved)
                return head('recording', 'Nothing was recorded') + '<div class="gl-read"><p>No microphone or camera was recording.</p><p class="m">Check they are plugged in and switched on, then try again.</p></div><div class="gl-go">' +
                    btn('again', 'again', 'Try again', 'p') + btn('check', 'kit', 'Mic and cameras') + btn('go', 'onward', x ? 'Back to the project' : 'Home') + '</div>';
            return head('recording', b.name + ' is recorded') + `<div class="gl-read">${said}</div><div class="gl-go">` +
                (more ? btn('go', 'onward', 'Next part', 'p') : btn('go', 'onward', x ? 'Back to the project' : 'Home', 'p')) + btn('again', 'again', 'Record it again') +
                (redo ? btn('redo', 'redo', `Read ${redo} line${redo === 1 ? '' : 's'} again`) : '') + (reviewHas() ? btn('listen', 'listen', 'Listen back') : '') + '</div>';
        },
    };
    const BACK = { net: ['home', 'gl-net'], netjoin: ['net', 'gl-join'], netwifi: ['netdev', 'gl-wifi'], projects: ['home', 'gl-projects'], kit: ['home', 'gl-kit'] };

    // -------------------------------------------------------------- drawing it
    const showing = () => !root.hidden && root.getClientRects().length > 0;
    // Where the highlight belongs on this page
    function rest() {
        const at = S.at && byId(S.at);
        return at && root.contains(at) && !at.disabled ? at : root.querySelector('#gl-next, .gl-go button:not(:disabled), #gl-list button') || root.querySelector('button');
    }
    function light() {
        const scope = menuScope();
        if (!showing() || !scope || scope.id !== 'editor-container') return;
        padNav.scope = scope;
        padFocus(rest());
    }
    function draw() {
        raise();
        const x = part();
        if ((S.page === 'project' && !pjGet(S.pid)) || (S.page === 'ready' && S.part && !x && !S.want)) { go('projects'); return; }
        const html = PAGES[S.page]();
        if (html !== drawn) {
            const had = padNav.el && root.contains(padNav.el) ? padNav.el.id : '', list = byId('gl-list'), top = list ? list.scrollTop : 0;
            drawn = html;
            root.innerHTML = html;
            if (byId('gl-list')) byId('gl-list').scrollTop = top;
            if (had) { const el = byId(had); if (el && !el.disabled) padFocus(el); else light(); }
        }
        const name = x ? x.name : standbyTitle() || 'Ready', key = name + '|' + what(x);
        if (up.dataset.key !== key) {
            up.dataset.key = key;
            up.innerHTML = `<button type="button" id="gl-up-start" class="p pad-focus" tabindex="-1">Start</button><button type="button" id="gl-up-back" tabindex="-1">${S.part ? 'Back to the project' : 'Home'}</button><span><b>${escapeHtml(name)}</b><i>${escapeHtml(what(x))}</i></span>`;
        }
        clock();
        hints();
        // Start has just become possible: it is next
        if (S.fresh || !padNav.el) { if (S.fresh) S.at = 'gl-start'; S.fresh = false; light(); }
    }
    // Its news: a change that is being tried has a page of its own, wherever it was asked for
    function netDraw() {
        if (S.page === 'home') { if (showing()) draw(); return; }
        if (!onNet()) return;
        const p = net.phase();
        if (p === 'try' && S.page !== 'nettry') go('nettry');
        else if (p === 'doing' && S.page !== 'net') go('net');
        else if (!p && S.page === 'nettry') go('net');
        else if (S.page === 'netask' && !net.N.plan) go('net');
        else draw();
    }
    async function netPlan(ask) { if (await net.plan(ask)) go('netask', { from: S.page, was: S.at }); }
    function clock() {
        const left = byId('gl-left'); if (left) left.textContent = net.clock();
         const t = byId('gl-time'); if (t && free.on) t.textContent = freeClock(); }
    function hints() {
        const here = showing(), p = here ? S.page : '', bit = (b, words) => `<span><b>${b}</b>${words}</span>`;
        const html = bit('A', p === 'reading' ? 'Stop' : p === 'kit' ? 'Change' : 'Choose') + (p === 'home' || p === 'reading' || p === 'nettry' ? '' : bit('B', 'Back')) + (p === 'reading' ? '' : bit('Arrows', 'Move')) + bit('Hold ☰', 'Flip the screen');
        if (html !== hinted) { hinted = html; hint.innerHTML = html; }
    }
    function go(page, more, at) {
        Object.assign(S, { page, at: at || '', note: '' }, more);
        if (padNav.el && root.contains(padNav.el)) { padNav.el.classList.remove('pad-focus'); padNav.el = null; }
        draw();
        light();
    }
    function home() { go('home', { pid: '', part: '', want: null }); }
    function toProject(at) { S.want = null; if (pjGet(S.pid)) go('project', { part: '' }, at ? 'gl-x-' + at : ''); else home(); }

    // -------------------------------------------------------- going to a part
    // Studio is asked, so the recording is filed under the part, and it puts the part's script up
    function film(pid, id) {
        const x = ptGet(pid, id);
        if (!x) return;
        if (!reads(x)) { toast('Start an interview from Studio on your phone or computer', 'info'); return; }
        choose(pid);
        go('ready', { pid, part: id, loose: false, want: { asked: Date.now(), done: false } });
        pjAsk({ do: 'part_film', id: pid, part: id }, '');
    }
    function choose(pid) { if (pj.current !== pid) sendWs({ type: 'project', do: 'choose', id: pid }); }
    // Its answer. True when it is dealt with here
    function filmed(ok, why) {
        if (S.page !== 'ready' || !S.want) return ok;
        const x = part();
        if (!ok && x && /^(GORILLAGEAR Studio isn't open|Studio didn't answer)/.test(why || '')) {
            // The read doesn't need Studio: only the tick does
            S.loose = true;
            if (x.script) sendWs({ type: 'load_sample', filename: x.script.filename, source: x.script.source || 'samples' });
            toast("Studio isn't answering. You can record, but the part won't be ticked", 'warning');
        } else if (!ok) { toProject(S.part); return false; }
        S.want.done = true;
        S.want.asked = Date.now();
        draw();
        return true;
    }
    // Record pressed in Studio, on a phone or a computer: this screen goes to it
    function pressed(x) {
        if (S.want && S.part === x.id && S.pid === pj.filming.in) return;
        go('ready', { pid: pj.filming.in, part: x.id, loose: false, want: { asked: Date.now(), done: true } });
    }
    // Once all of it is here the script comes up, from its top
    function raise() {
        const w = S.want, x = part();
        if (!w || !w.done || S.page !== 'ready' || !x || prompterActive() || free.on) return;
        if (!x.script) { S.want = null; S.fresh = true; }
        else if (fits(x)) { S.want = null; read(true); }
        else if (Date.now() - w.asked > 5000) { S.want = null; S.fresh = true; S.note = "Its script couldn't be put up. Press Start to talk without it, or go back and try again."; }
    }
    function read(top) {
        if (prompterActive() || free.on || !(scriptHtml && totalWords)) return;
        previewing = true;
        activatePrompterMode(top || currentWordIndex >= totalWords - 2 ? 0 : currentWordIndex);
        if (top) RUN.top();
        battRender();           // small, out of the way of the script
    }

    // -------------------------------------------------------------- recording
    function began() {
        const x = part() || (S.pid ? null : ptNow()), pid = part() ? S.pid : x ? pj.filming.in : '';
        S.want = null;
        S.began = { pid, part: x ? x.id : '', name: x ? x.name : free.on ? free.name || 'Freestyle' : standbyTitle() || 'Your recording', was: x ? x.recordings || 0 : 0, what: free.on && free.sound ? 'Sound only' : what(x), loose: S.loose, talk: !!free.on, kept: S.live };
    }
    // The recorder's news: whether the microphone or a camera is being recorded now
    function rolling(d) {
        S.live = !!d.sound || (d.cameras || []).some(c => c.recording === true);
        if (S.live && S.began && (prompterActive() || free.on)) S.began.kept = true;
    }
    function stopped() { go('stopped', { note: '' }); }
    function freestyle() {
        if (free.on && S.page !== 'reading') { began(); go('reading'); }
        else if (!free.on && S.page === 'reading') stopped();
    }

    const DO = {
        next() { const n = next(); if (n) film(n.p.id, n.x.id); },
        script() { go('ready', { pid: '', part: '' }); read(); },
        scripts() { if (S.page === 'projects') S.at = 'gl-scripts'; standbyPick(); },
        projects() { go('projects'); },
        project(id) {
            const x = todo(id);
            choose(id);
            if (pjGet(id).parts) go('project', { pid: id }, x ? 'gl-x-' + x.id : ''); else { S.at = 'gl-p-' + id; pjArrived({ current: id }); standbyPick(); }
        },
        more() { S.at = 'gl-more'; pjAll = false; standbyPick(); },
        record(id) { film(S.pid, id); },
        kit() { go('kit', { back: S.page === 'stopped' }); },
        last() { S.at = 'gl-last'; standbyFootage(true); if (padNav.el) padFocus(padDefault(menuScope(), padItems(menuScope()))); },
        how() { S.at = 'gl-how'; showMe.open(); },
        settings() { S.at = 'gl-settings'; standbyShow(false); },
        net() { net.N.note = ''; go(net.phase() === 'try' ? 'nettry' : 'net'); net.load(); },
        netdev(id) { const d = net.device(id); net.N.note = ''; go('netdev', { dev: id }, d && d.job !== 'spare' ? 'gl-j-' + d.job : ''); },
        netjob(job) { const d = net.device(S.dev); if (d && d.job !== job) { S.at = 'gl-j-' + job; netPlan({ device: S.dev, job }); } },
        netband() { S.at = 'gl-band'; netPlan({ band: net.N.s.band === '5' ? '2.4' : '5' }); },
        netwifi() { net.N.note = ''; go('netwifi'); },
        netuse(name) { if (name !== net.N.s.wifi) { S.at = 'gl-w-' + net.N.s.saved.indexOf(name); netPlan({ wifi: name }); } },
        netown() { netPlan({ device: 'own', job: 'hot' }); },
        netagain() { net.load(); },
        netafter() { net.after(!net.N.s.after); },
        async netjoin() { if (await net.how()) go('netjoin'); },
        async netgo() { if (await net.go()) go('net'); },
        netkeep() { net.keep(); },
        netback() { net.back(); },
        mode() { standbyMode(standby.mode === 'audio' ? 'video' : 'audio').then(draw); },
        mic() { S.at = 'gl-mic'; standbyCheck(true); },
        cams() { S.at = 'gl-cams'; standbyCams(true); },
        flip() { flip(); },
        read() { read(); },
        talk() { const x = part(); if (x && !free.on) ptTalk(x); },
        back() { back(); },
        stop() { sendWs({ type: 'stop_freestyle' }); },
        onward() { const b = S.began, x = b && todo(b.pid, b.part); S.pid = b ? b.pid : ''; toProject(x ? x.id : ''); },
        again() {
            const b = S.began;
            if (b && ptGet(b.pid, b.part)) film(b.pid, b.part);
            else if (b && b.talk) sendWs({ type: 'start_freestyle', mode: 'new', target: '', ...(b.what === 'Sound only' ? { sound: true } : {}) });
            else { go('ready', { pid: '', part: '' }); read(true); }
        },
        redo() { standbyRetakes(); },
        listen() { S.at = 'gl-listen'; standbyReview(true); },
    };
    root.addEventListener('click', e => {
        const b = e.target.closest('[data-gl]');
        if (b && !b.disabled) DO[b.dataset.gl](b.dataset.id);
    });
    up.addEventListener('click', e => { if (e.target.id === 'gl-up-start') RUN.record(); else if (e.target.id === 'gl-up-back') RUN.stop(); });

    // Down from the wide button is Projects, the first under it, and not the one in the middle. Up is Settings, not the guide
    function move(el, dir) { return el.id !== 'gl-next' ? null : dir === 'down' ? byId('gl-projects') : dir === 'up' ? byId('gl-settings') : null; }
    function back() {
        if (S.page === 'project') go('projects', {}, 'gl-p-' + S.pid);
        else if (S.page === 'ready') toProject(S.part);
        else if (S.page === 'nettry') return;           // Keep it or Go back: one of the two
        else if (S.page === 'netask') { net.drop(); go(S.from || 'net', {}, S.was); }
        else if (S.page === 'netdev') go('net', {}, 'gl-d-' + S.dev);
        else if (S.page === 'stopped') { S.pid = S.began ? S.began.pid : ''; toProject(S.began && S.began.part); }
        else if (S.page === 'kit' && S.back) go('stopped', { back: false }, 'gl-again');       // looked at because nothing was recorded
        else if (BACK[S.page]) go(BACK[S.page][0], {}, BACK[S.page][1]);
    }

    // ------------------------------------------------------------- the mirror
    // One flip for the menus and the script. Off remembers which way the glass was, for the next On
    function flip() {
        const h = byId('setting-mirrorHorizontal'), v = byId('setting-mirrorVertical');
        let kind = 'v';
        try {
            kind = localStorage.getItem('autocue.flip') || 'v';
            if (h.checked || v.checked) localStorage.setItem('autocue.flip', (h.checked ? 'h' : '') + (v.checked ? 'v' : ''));
        } catch (e) { /* no storage: upside down, as most of these are */ }
        const on = !(h.checked || v.checked);
        h.checked = on && kind.includes('h');
        v.checked = on && kind.includes('v');
        v.dispatchEvent(new Event('change', { bubbles: true }));
        saveConfig();
        draw();
    }
    // The controller's ☰ held is the flip, wherever you are. Let go sooner, it is what it always was
    const HOLD = 700, held = {};
    function menuButton(key, down, was, ts, press) {
        if (down && !was) held[key] = { ts, done: false };
        const h = held[key];
        if (!h) return;
        if (down && !h.done && ts - h.ts >= HOLD) { h.done = true; flip(); }
        if (!down) { delete held[key]; if (!h.done) press(); }
    }

    byId('setting-mirrorMenus').closest('.setting-row').classList.add('gl-off');
    setInterval(() => { if (showing() && (onNet() || (S.page === 'home' && Date.now() - net.N.at > 20000))) net.load(); }, 3000);
    net.load();
    setInterval(() => {
        if (S.want) draw();
        clock();
        hints();                // Settings and the other panes open without a word to this
    }, 500);
    return {
        on: true, draw, hints, light, home, rest, film, filmed, pressed, began, stopped, rolling, freestyle, flip, menuButton, showing, back, move,
        atHome: () => showing() && S.page === 'home',
        // The script was only looked at, and is put away
        away: () => { battRender(); if (S.part) toProject(S.part); else home(); },
        thrown: () => { S.pid = S.began ? S.began.pid : ''; toProject(S.began && S.began.part); },
        // ☰ on these pages: Start where there is one
        start: () => { if (S.page === 'ready') { const b = byId('gl-start'); if (b && !b.disabled) b.click(); } },
        // The projects have come for the first time: a part pressed before this screen started isn't gone to
        fresh: () => { const f = first; first = false; return f; },
        page: () => S.page,
    };
}
