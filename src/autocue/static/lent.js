// The cameras of this machine used by another one: the question the first time, and what always shows while one is used.
// The SAME FILE is in Studio (internal/hub/web) and PiPrompter (static): change both. It brings its own look, in the theme's colours.
(() => {
  'use strict';
  const el = (tag, attrs = {}, ...kids) => {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) if (k.startsWith('on')) e[k] = v; else e.setAttribute(k, v);
    e.append(...kids);
    return e;
  };
  const LOOK = 2000; // ms between two looks. Studio answers it by itself while nobody borrows
  let use = null, now = { asks: [], using: [] }, ahead = 0, line = null, dialog = null, small = null, pictured = '', drawn = '', busy = false;

  const clock = (since) => { const s = since ? Math.max(0, Math.floor((Date.now() - ahead - since) / 1000)) : 0; return [s >= 3600 ? Math.floor(s / 3600) : null, Math.floor(s / 60) % 60, s % 60].filter((x) => x !== null).map((x) => String(x).padStart(2, '0')).join(':'); };
  const thisOne = () => (now.device && now.device !== 'computer' ? now.device : 'computer');
  const using = () => [...new Map((now.using || []).map((u) => [`${u.id}|${u.camera}`, u])).values()];
  // Looked at from another device, "this iPad" would be the wrong one
  const where = () => use?.where?.() || `this ${thisOne()}`;
  const words = (u) => `${u.name} is ${u.recording ? 'recording with' : 'using'} ${u.camera_name.replace(`this ${thisOne()}’s`, `${where()}’s`)}`;
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c]);

  /** The same line as a part of a page that is drawn as text. */
  const strip = () => { const all = using(); return all.length ? `<div class="lent-strip" role="status">${all.map((u) => `<p>${u.recording ? `<b class="lent-rec"><i></i><span data-lent="${u.since || ''}">${clock(u.since)}</span></b>` : ''}<span>${esc(words(u))}</span></p>`).join('')}</div>` : ''; };

  const STYLE = `.lent-ask{position:fixed;inset:0;z-index:2147483000;display:grid;place-items:center;padding:12px;background:rgb(0 0 0/.6)}
.lent-ask>div{box-sizing:border-box;width:min(480px,100%);max-height:100%;overflow:auto;padding:26px;display:flex;flex-direction:column;gap:14px;background:var(--panel);color:var(--text);border:1px solid var(--line);border-radius:18px;font:400 16px/1.45 Inter,"Segoe UI",system-ui,sans-serif}
.lent-ask h2{margin:0;font:600 22px/1.3 Inter,"Segoe UI",system-ui,sans-serif;color:var(--text)} .lent-ask p{margin:0;color:var(--muted)}
.lent-ask .lent-do{display:flex;flex-wrap:wrap;justify-content:flex-end;gap:10px;margin-top:6px}
.lent-ask button{min-height:52px;padding:0 24px;border:0;border-radius:12px;background:var(--raised);color:var(--text);font:600 17px/1.2 Inter,"Segoe UI",system-ui,sans-serif;cursor:pointer}
.lent-ask button:focus-visible{outline:3px solid var(--focus,var(--gg-focus));outline-offset:2px} .lent-ask button.p{background:var(--accent);color:var(--on-accent)} .lent-ask button:disabled{opacity:.6} .lent-ask .lent-wrong{color:var(--error-text)}
.lent-line{position:fixed;z-index:2147482000;top:calc(18px + env(safe-area-inset-top));left:18px;right:18px;pointer-events:none;color:var(--text);font:400 15px/1.35 Inter,"Segoe UI",system-ui,sans-serif}
.lent-strip{display:flex;flex-direction:column;gap:6px} .lent-strip p{margin:0;display:flex;align-items:center;gap:12px;min-height:30px}
.stage>.lent-strip{flex:none;padding:5px 12px;background:var(--panel);font-size:14px} .lent-line p>span{padding:10px 14px;border-radius:10px;background:var(--raised)}
.lent-rec{display:inline-flex;align-items:center;gap:8px;padding:4px 10px;border-radius:8px;background:var(--rec);color:var(--on-rec,white);font-weight:600;font-variant-numeric:tabular-nums} .lent-line .lent-rec{padding:10px 14px;border-radius:10px} .lent-rec i{width:9px;height:9px;border-radius:50%;background:currentColor}
.lent-picture{position:fixed;z-index:2147481000;right:calc(18px + env(safe-area-inset-right));bottom:calc(18px + env(safe-area-inset-bottom));width:min(230px,28vw);max-height:32vh;object-fit:contain;border-radius:12px;pointer-events:none}`;

  function draw() {
    const shows = use.shows(), ask = shows.ask ? now.asks?.[0] : null, all = using();
    const key = JSON.stringify([ask, busy, now.device]);
    if (key !== drawn) {
      drawn = key;
      const held = dialog?.contains(document.activeElement);
      dialog?.remove();
      dialog = null;
      if (ask) {
        const wrong = el('p', { class: 'lent-wrong', role: 'alert' });
        const press = (what) => async () => {
          busy = true; draw();
          let why = '';
          try { await use.answer(what, ask.id); } catch (e) { why = e.message; }
          busy = false;
          await look();
          if (why && dialog) dialog.querySelector('.lent-wrong').textContent = why;
        };
        const off = busy ? { disabled: '' } : {}, no = el('button', { ...off, onclick: press('decline') }, 'Not now');
        dialog = el('div', { class: 'lent-ask', role: 'alertdialog', 'aria-modal': 'true', 'aria-labelledby': 'lentTitle' }, el('div', {},
          el('h2', { id: 'lentTitle' }, `Let ${ask.name} use ${where()}’s cameras?`),
          el('p', {}, `${ask.name} will be able to see through them and record with them, whenever Studio is open on ${where()}. ${where()[0].toUpperCase()}${where().slice(1)} always shows when that happens.`),
          el('p', {}, 'You’re asked once. Change it in Settings, Cameras.'), wrong,
          el('div', { class: 'lent-do' }, no, el('button', { class: 'p', ...off, onclick: press('allow') }, 'Allow'))));
        document.body.append(dialog);
        if (!held && !busy) no.focus({ preventScroll: true });
      }
    }
    if (dialog && use.theme) dialog.dataset.ggTheme = use.theme();
    const says = shows.line ? strip() : '';
    if (!says) { line?.remove(); line = null; }
    else {
      line ||= el('div', { class: 'lent-line' });
      if (line.dataset.of !== JSON.stringify(all)) { line.dataset.of = JSON.stringify(all); line.innerHTML = says; }
      line.style.transform = shows.flip || '';
      if (use.theme) line.dataset.ggTheme = use.theme();
      if (!line.isConnected) document.body.append(line);
    }
    const camera = shows.picture && !document.hidden && all.length ? (all.find((u) => u.recording) || all[0]).camera : '';
    if (camera !== pictured) {
      pictured = camera;
      if (small) { small.src = ''; small.remove(); small = null; } // or the picture would go on, unseen
      if (camera) document.body.append(small = el('img', { class: 'lent-picture', alt: 'What the camera sees', src: use.picture(camera) }));
    }
  }

  async function look() {
    let next;
    try { next = await use.look(); } catch { next = null; }
    if (next) {
      const was = JSON.stringify([now.asks, now.using, now.device]);
      if (next.now) ahead = Date.now() - next.now;
      now = next;
      if (was !== JSON.stringify([now.asks, now.using, now.device])) use.changed?.();
    }
    draw();
  }

  /** look() gives { asks, using, device, now } or null; answer(what, id); picture(camera) an address; shows() which of { ask, line, picture } belong on this
   *  page now, and { flip } a transform for a screen read in a mirror; theme() the colours, where the page itself hasn't them;
   *  where() the machine's name on a page of another device. */
  function start(what) {
    use = what;
    document.head.append(el('style', {}, STYLE));
    let at = 0;
    const again = async () => { clearTimeout(at); try { await look(); } finally { clearTimeout(at); at = setTimeout(again, LOOK); } };
    document.addEventListener('visibilitychange', again);
    setInterval(() => { for (const t of document.querySelectorAll('[data-lent]')) { const s = clock(Number(t.dataset.lent)); if (t.textContent !== s) t.textContent = s; } }, 500);
    again();
    return { look: again, draw };
  }
  window.Lent = { start, strip };
})();
