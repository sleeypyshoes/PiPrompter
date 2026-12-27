/*
 * One sound at a time, on every screen. Starting anything here stops whatever else is playing, on this page, on another one
 * and on the prompter's own speakers; and while anything plays anywhere there is a Stop for it (server.py, "one sound at a
 * time"). Drawn by the prompter and by the remote. On 27 December 2026 two sounds played over each other,
 * and a preview went on playing after a read was carried on.
 *
 * Nothing has to ask: every <audio> and <video> with sound that starts is seen, but for a live one (srcObject), which is
 * somebody talking and not a recording. Players that are one sound between them (sound-pick.js changes from one version to
 * another without a gap) have the same `oneSound`. Sound made another way says so with begin(key, stop) and end(key).
 *
 *   OneSound.start(host, send)   where the Stop goes, and how the prompter is told
 *   OneSound.heard(message)      `sounding` and `stop_sound` from the prompter, and `init`
 *   OneSound.stop()              everything on this page
 */
'use strict';
const OneSound = (() => {
    const me = Math.random().toString(36).slice(2, 12), SETTLES = 250;
    const on = new Map();                       // what plays on this page: its key, and how to stop it
    let send = () => {}, card = null, playing = '', told = false;

    function draw() {
        if (card) card.hidden = !on.size && !playing;
        if (typeof toastPlace === 'function') toastPlace();
    }
    function tell() {
        if (told === on.size > 0) return;
        told = on.size > 0;
        send({ type: 'sounding', on: told, id: me });
    }
    function begin(key, stop) {
        [...on].forEach(([other, halt]) => { if (other !== key) { on.delete(other); halt(); } });
        on.set(key, stop);
        // Said each time, not only the first: another page may have begun since
        told = true;
        send({ type: 'sounding', on: true, id: me });
        draw();
    }
    // One piece often follows another at once: it is over when nothing has followed for a moment
    function end(key) {
        if (!on.delete(key)) return;
        setTimeout(tell, SETTLES);
        setTimeout(draw, SETTLES);
    }
    function stop() {
        [...on].forEach(([key, halt]) => { on.delete(key); halt(); });
        tell();
        draw();
    }

    const groups = new Map();                   // a key, and its players that are playing
    function settle(player) {
        const key = player.oneSound || player, group = groups.get(key);
        if (!group || !player.paused && !player.ended) return;
        group.delete(player);
        if (!group.size) { groups.delete(key); end(key); }
    }
    const play = HTMLMediaElement.prototype.play;
    HTMLMediaElement.prototype.play = function () {
        if (!this.muted && !this.srcObject) {
            const key = this.oneSound || this;
            if (!groups.has(key)) groups.set(key, new Set());
            groups.get(key).add(this);
            if (!this.seenByOneSound) {
                this.seenByOneSound = true;
                ['pause', 'ended', 'error', 'emptied'].forEach(what => this.addEventListener(what, () => settle(this)));
            }
            begin(key, () => { const all = [...(groups.get(key) || [])]; groups.delete(key); all.forEach(p => p.pause()); });
        }
        const going = play.call(this);
        if (going) going.catch(() => settle(this));
        return going;
    };

    return {
        begin, end, stop,
        start(host, how) {
            send = how;
            card = document.createElement('div');
            card.id = 'sound-on'; card.className = 'toast info'; card.hidden = true;
            card.setAttribute('role', 'status');
            const say = document.createElement('span'), button = document.createElement('button');
            say.textContent = 'Sound is playing';
            button.type = 'button'; button.id = 'sound-stop'; button.textContent = 'Stop sound';
            button.addEventListener('click', e => { e.stopPropagation(); stop(); playing = ''; draw(); send({ type: 'stop_sound' }); });
            card.append(say, button);
            host.append(card);
        },
        heard(message) {
            if (message.type === 'stop_sound') { playing = ''; stop(); return; }
            playing = message.type === 'init' ? message.sounding || '' : message.id || '';
            if (playing && playing !== me) stop();                              // the newest one is heard
            else if (playing === me && !on.size) playing = '';
            draw();
        },
    };
})();
