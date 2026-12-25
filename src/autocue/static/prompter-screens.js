/*
 * The remote's "Phone or tablet as prompter": the button that makes this device the prompter's screen, and the ones that
 * are now, each with its own text size, sides and mirroring, to set while it is behind the glass (prompter_screens.py).
 *
 * PrompterScreens(box, send, line)      .see(list)   the screens, as the prompter says them
 * The names are typed by other people: always set as text.
 */
'use strict';
function PrompterScreens(box, send, line) {
    let screens = [];
    const make = (tag, set, ...kids) => { const el = Object.assign(document.createElement(tag), set); el.append(...kids); return el; };
    const rows = make('div', {});
    box.append(
        make('div', { className: 'note', textContent: 'Have your own prompter? Put this phone or tablet in it. It shows the script and moves with the reader, and you start and stop from another device.' }),
        make('button', { className: 'go-btn', type: 'button', id: 'as-prompter', onclick: () => { location.href = '/prompter'; } },
            'Use this device as the prompter'),
        rows);
    function row(s) {
        const set = look => send({ type: 'prompter_look', id: s.id, look });
        const button = (text, label, press, on) => {
            const b = make('button', { className: 'small-btn', type: 'button', textContent: text, onclick: press });
            b.setAttribute('aria-label', `${label}, ${s.name}`);
            if (on !== undefined) { b.setAttribute('aria-pressed', on); if (on) b.style.borderColor = 'var(--gg-accent-text)'; }
            b.dataset.key = s.id + label;
            return b;
        };
        const line = (text, ...buttons) => make('div', { className: 'row' }, make('span', { className: 'lbl', textContent: text }), ...buttons);
        const size = s.shown || 48, by = size >= 60 ? 4 : 2;
        const how = !s.ready ? 'Open, but not showing the script yet' : s.awake ? 'Showing the script' : 'Showing the script. It may switch itself off: check its Auto-Lock setting';
        return make('div', { className: 'ps-screen' },
            make('div', { className: 'rec-row' }, make('div', { className: 'rec-info' },
                make('div', { className: 'rec-name', textContent: s.name }), make('div', { className: 'rec-meta', textContent: how }))),
            line(`Text size ${size}`, button('−', 'Smaller text', () => set({ size: size - by })), button('+', 'Larger text', () => set({ size: size + by }))),
            line(`Side margin ${s.look.margin}%`, button('−', 'Narrower sides', () => set({ margin: s.look.margin - 1 })), button('+', 'Wider sides', () => set({ margin: s.look.margin + 1 }))),
            line('Mirror', button(s.look.mirror ? 'On' : 'Off', 'Mirror left/right', () => set({ mirror: !s.look.mirror }), !!s.look.mirror)),
            line('Upside down', button(s.look.flip ? 'On' : 'Off', 'Flip upside down', () => set({ flip: !s.look.flip }), !!s.look.flip)));
    }
    return {
        see(list) {
            screens = Array.isArray(list) ? list : [];
            const held = document.activeElement && rows.contains(document.activeElement) ? document.activeElement.dataset.key : '';
            rows.replaceChildren(...screens.map(row));
            if (held) { const b = [...rows.querySelectorAll('button')].find(x => x.dataset.key === held); if (b) b.focus({ preventScroll: true }); }
            if (line) line.textContent = screens.length ? screens.map(s => s.name).join(', ') : 'None';
        },
    };
}
