/* How the two pages move: a press, a choice sliding over, a panel opening, a tab arriving, the highlight on the word.
   The curve and the times are the Gorilla Gear app's. All of it is in this one file, and only for show: a button acts,
   a state is shown and a panel is open or shut before anything here moves. Without this file, or where the device asks
   for reduced motion, the pages work the same and stand still.

   What is moved is `translate`, `scale` and `opacity`, never `transform`: the glass turns its menus round with that.
   The script's own scrolling is glide.js, and none of this touches it. */
(() => {
    const CURVE = 'cubic-bezier(0.22, 0.9, 0.3, 1)', DOWN = 50, BACK = 180, SLIDE = 220, FADE = 200, FOLD = 260, SHEET = 300, ARRIVE = 240, DROP = 140;
    const still = matchMedia('(prefers-reduced-motion: reduce)');

    // Two or three choices in one box, with a thumb that slides to the one that is on; and tabs with a line that does
    const BOXES = '#mover-how, #mover-bar, .sb-seg:not(.side-pill)', LINES = '#lib-tabs';
    const PRESSED = ':where(button, .sec-head, [role="button"], a.ctl)';
    const POPS = ':is(#rec-pop, #snd-pop, #lib-sheet, #ph-shade, #edit-pop, #free-pick, #phone-pop, #pj-pop, #osk)';

    const css = `
@property --mo-rise { syntax: '<length>'; inherits: true; initial-value: 0px; }
@keyframes mo-arrive { from { opacity: 0; translate: 18px 0; } }
@keyframes mo-rise { from { opacity: 0; translate: 0 10px; } }
@keyframes mo-in { from { opacity: 0; } }
@keyframes mo-side { from { opacity: 0; translate: -28px 0; } }

@media (prefers-reduced-motion: no-preference) {
    /* A press: at once, and quick to come back. Held down, the button is as big to the finger as it was */
    ${PRESSED} { transition: scale ${BACK}ms ${CURVE}, opacity ${BACK}ms ${CURVE}, background-color ${BACK}ms, border-color ${BACK}ms, color ${BACK}ms; }
    ${PRESSED}:where(:active:not(:disabled)) { scale: 0.94; opacity: 0.85; transition-duration: ${DOWN}ms; }
    ${PRESSED}:where([data-mo-wide]:active:not(:disabled)) { scale: 0.98; opacity: 0.8; }
    ${PRESSED}:where(:active:not(:disabled))::before { content: ''; position: absolute; inset: -4%; }

    /* The thumb. Its box is the choice's own, measured below */
    :where([data-mo-box]) { position: relative; }
    [data-mo-slide] { isolation: isolate; }
    [data-mo-slide]::before { content: ''; position: absolute; z-index: -1; left: 0; top: 0; width: var(--mo-w); height: var(--mo-h); translate: var(--mo-x) var(--mo-y);
        border-radius: var(--mo-r); background: var(--gg-accent); pointer-events: none; }
    [data-mo-slide="on"]::before { transition: translate ${SLIDE}ms ${CURVE}, width ${SLIDE}ms ${CURVE}; }
    #mover-how[data-mo-slide] { background: var(--gg-raised); }
    #deck #mover-how[data-mo-slide] > button, #mover-bar[data-mo-slide] > button, #standby .sb-seg[data-mo-slide] > .sb-btn { background: none; }
    #standby .sb-seg[data-mo-slide] > .sb-btn.on { border-color: transparent; }
    #lib-tabs[data-mo-slide] > button.on { border-color: var(--gg-line); }
    #lib-tabs[data-mo-slide]::before { z-index: 1; }

    /* Over the page: up as they come, away as they go. One that is going takes no press */
    ${POPS} { --mo-rise: 0px; transition: opacity ${FADE}ms ${CURVE}, --mo-rise ${FOLD}ms ${CURVE}, display ${FADE}ms allow-discrete; }
    ${POPS}[hidden] { opacity: 0; pointer-events: none; --mo-rise: 18px; }
    #edit-pop[hidden] { transition: none; }      /* back to the script being read: it is clear at once */
    :is(#rec-pop, #snd-pop) > * { translate: 0 var(--mo-rise); }
    :is(#lib-sheet, #edit-pop, #free-pick, #phone-pop, #pj-pop, #osk) { translate: 0 var(--mo-rise); }
    @starting-style { ${POPS} { opacity: 0; --mo-rise: 18px; } }
    /* The three dots: a sheet from the bottom edge, and on a computer a menu under the button */
    @media (max-width: 1119px) {
        #ph-sheet { transition: translate ${SHEET}ms ${CURVE}, display ${SHEET}ms allow-discrete; }
        #ph-sheet[hidden] { translate: 0 100%; pointer-events: none; }
        @starting-style { #ph-sheet { translate: 0 100%; } }
    }
    @media (min-width: 1120px) {
        #ph-sheet { transition: opacity ${DROP}ms ${CURVE}, translate ${DROP}ms ${CURVE}, display ${DROP}ms allow-discrete; }
        #ph-sheet[hidden] { opacity: 0; translate: 0 -4px; pointer-events: none; }
        @starting-style { #ph-sheet { opacity: 0; translate: 0 -4px; } }
    }

    /* What unfolds in the page */
    :root { interpolate-size: allow-keywords; }
    #keys, .set-sec[data-mo-fold] > .sec-body { overflow: clip; transition: height ${FOLD}ms ${CURVE}, opacity ${FADE}ms, padding ${FOLD}ms ${CURVE}, display ${FOLD}ms allow-discrete; }
    #keys[hidden], .set-sec[data-mo-fold]:not(.open) > .sec-body { height: 0; opacity: 0; padding-block: 0; pointer-events: none; }
    @starting-style { #keys, .set-sec[data-mo-fold].open > .sec-body { height: 0; opacity: 0; padding-block: 0; } }
    #free-box, #mover-lost, #mover-offer, #done-bar, #mover-speed:not([hidden]), #mover-voice-say, #player, #preview-wrap { animation: mo-in ${FADE}ms ${CURVE}; }

    /* A page or a tab arriving. The pictures of the cameras come up where they are */
    #tab-live, #tab-scripts, #tab-settings, .set-group, #review-list { animation: mo-arrive ${ARRIVE}ms ${CURVE}; }
    #tab-cams, #cams-view, #lib-list { animation: mo-in ${ARRIVE}ms ${CURVE}; }
    :is(#sb-main, #sb-review, #sb-footage, #sb-scripts, #sb-check, #sb-cams), #menu-body .settings-section.shown { animation: mo-rise ${ARRIVE}ms ${CURVE}; }
    #settings-panel.overlay { animation: mo-side ${SHEET}ms ${CURVE}; }

    /* The word being read, on the remote: its colour is a box of its own, behind all the words, so that it can glide */
    #preview { isolation: isolate; }
    body:not(.reading.steady) #preview .word.current { background: none; position: relative; }
    body:not(.reading.steady) #preview .word.current::before { content: ''; position: absolute; inset: 0; z-index: -1; border-radius: 3px; background: var(--gg-accent); transform-origin: 0 50%; }
}
/* No movement at all where that is asked for, the pages' own included */
@media (prefers-reduced-motion: reduce) {
    *, *::before, *::after { animation-duration: 0s !important; animation-delay: 0s !important; animation-iteration-count: 1 !important; transition-duration: 0s !important; transition-delay: 0s !important; }
}`;
    const sheet = document.createElement('style');
    sheet.id = 'motion';
    sheet.textContent = css;
    document.head.append(sheet);

    // ------------------------------------------------------------ a press
    document.addEventListener('pointerdown', e => {
        const b = e.target.closest && e.target.closest('button, .sec-head, [role="button"], a.ctl');
        if (b) b.toggleAttribute('data-mo-wide', b.offsetWidth > 220);
    }, { capture: true, passive: true });
    document.addEventListener('touchstart', () => {}, { passive: true });       // Safari shows a press only where touches are listened for
    // Pressed by a key or a controller: there is no finger to show it
    document.addEventListener('click', e => {
        if (still.matches || e.detail) return;
        const b = e.target.closest('button');
        if (b && !b.disabled) b.animate([{ scale: b.offsetWidth > 220 ? 0.98 : 0.94, opacity: 0.85 }, { scale: 1, opacity: 1 }], { duration: BACK, easing: CURVE });
    }, { capture: true, passive: true });

    // A section of the settings folds when its line is pressed. Opened by the page, to be scrolled to, it is open at once
    const fold = e => {
        const h = e.target.closest && e.target.closest('.sec-head'), s = h && !e.target.closest('.switch') && h.parentElement;
        if (!s || e.type === 'keydown' && (e.target !== h || e.key !== 'Enter' && e.key !== ' ')) return;
        s.dataset.moFold = '';
        clearTimeout(s.moFold); s.moFold = setTimeout(() => { delete s.dataset.moFold; }, FOLD + 60);
    };
    ['click', 'keydown'].forEach(k => document.addEventListener(k, fold, { capture: true, passive: true }));

    // ------------------------------------------------- the choice that is on
    function put(box) {
        const on = still.matches ? [] : [...box.children].filter(b => b.classList.contains('on') && b.offsetWidth && b.id !== 'lib-sel'), line = box.matches(LINES);
        if (on.length !== 1) { delete box.dataset.moSlide; return; }
        const b = on[0], s = box.style, r = getComputedStyle(b), was = box.dataset.moSlide;
        s.setProperty('--mo-w', b.offsetWidth + 'px');
        s.setProperty('--mo-h', line ? '3px' : b.offsetHeight + 'px');
        s.setProperty('--mo-x', b.offsetLeft + 'px');
        s.setProperty('--mo-y', (line ? b.offsetTop + b.offsetHeight - 3 : b.offsetTop) + 'px');
        s.setProperty('--mo-r', line ? '0' : r.borderRadius);
        if (!was) { box.dataset.moSlide = 'still'; requestAnimationFrame(() => requestAnimationFrame(() => { if (box.dataset.moSlide) box.dataset.moSlide = 'on'; })); }
    }
    const boxes = [...document.querySelectorAll(BOXES + ', ' + LINES)];
    const seen = new MutationObserver(list => new Set(list.map(m => m.target.closest('[data-mo-box]'))).forEach(b => b && put(b)));
    // Another size (a turned phone, a page just shown): put there, not slid there
    const sized = new ResizeObserver(list => list.forEach(({ target: b }) => { delete b.dataset.moSlide; put(b); }));
    const within = new ResizeObserver(list => new Set(list.map(({ target: c }) => c.parentElement)).forEach(b => b && put(b)));
    boxes.forEach(b => {
        b.dataset.moBox = '';
        for (const c of b.children) { seen.observe(c, { attributes: true, attributeFilter: ['class', 'hidden'] }); within.observe(c); }
        sized.observe(b);
    });
    still.addEventListener('change', () => boxes.forEach(b => { delete b.dataset.moSlide; put(b); }));

    // -------------------------------------------- Start, Stop, Pause, Resume
    // The words and the colour are there at once; the sign beside them grows into place
    const GO = '#start-btn, #pause-btn, #nav-go', saying = new WeakMap();
    const said = new MutationObserver(list => new Set(list.map(m => m.target.closest(GO))).forEach(b => {
        if (!b || saying.get(b) === b.textContent) return;
        const first = !saying.has(b), ico = b.querySelector('.ico');
        saying.set(b, b.textContent);
        if (!first && ico && !still.matches) ico.animate([{ scale: 0.5, opacity: 0.3 }, { scale: 1, opacity: 1 }], { duration: SLIDE, easing: CURVE });
    }));
    document.querySelectorAll(GO).forEach(b => { saying.set(b, b.textContent); said.observe(b, { childList: true, subtree: true }); });

    window.Motion = {
        /* The highlight goes from one word to another in the same row. It covers the new word from the first moment and lets go
           of the old one, so it is never behind the voice. To another row, or far off, it is simply there. */
        glide(was, now) {
            if (still.matches || !was || !now || was === now || !now.animate || document.hidden) return;
            const a = was.offsetLeft, b = now.offsetLeft, w = now.offsetWidth, to = Math.max(a + was.offsetWidth, b + w), from = Math.min(a, b);
            if (!w || Math.abs(was.offsetTop - now.offsetTop) > 3 || to - from > 400) return;
            now.animate([{ translate: `${from - b}px 0`, scale: `${(to - from) / w} 1` }, { translate: '0 0', scale: '1 1' }],
                { duration: 160, easing: CURVE, pseudoElement: '::before' });
        },
        get still() { return still.matches; },
    };
})();
