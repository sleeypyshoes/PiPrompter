/* What the script does on a screen: where it is at any moment, following the voice (pace.js) or at a steady speed,
   and the two ways of drawing that. On the prompter the browser's own compositor moves the text: it is given the
   next seconds of the movement at once, so a busy page (or a busy Pi) does not show in it. */
(function (root) {
    const PaceFollower = root.PaceFollower || (typeof require !== 'undefined' ? require('./pace.js').PaceFollower : null);
    const FEEL = { slower: { settle: 2.0, most: 1.7 }, normal: { settle: 1.3, most: 2.1 }, quicker: { settle: 0.8, most: 2.7 } };
    const STEP = 1 / 60, RAMP = 0.4, BLEND = 0.6;

    /* The rows of the script: first word and middle of each. words: [[index, middle], ...] in order. */
    class Rows {
        constructor(words) {
            this.first = []; this.mid = []; let last = null;
            for (const [i, y] of words) { if (last === null || y - last > 4) { this.first.push(i); this.mid.push(y); last = y; } }
            this.words = words.length; this.end = words.length ? words[words.length - 1][0] : 0;
        }
        get empty() { return !this.first.length; }
        row(w) { let a = 0, b = this.first.length - 1; while (a < b) { const m = (a + b + 1) >> 1; if (this.first[m] <= w) a = m; else b = m - 1; } return a; }
        edge(i) {       // the line between row i - 1 and row i
            const m = this.mid, n = m.length; if (n < 2) return m[0] + (i ? 20 : -20);
            return i <= 0 ? m[0] - (m[1] - m[0]) / 2 : i >= n ? m[n - 1] + (m[n - 1] - m[n - 2]) / 2 : (m[i - 1] + m[i]) / 2;
        }
        count(i) { return Math.max(1, (i + 1 < this.first.length ? this.first[i + 1] : this.end + 1) - this.first[i]); }
        /* How far down a place is: even across a row, and with no step from one row to the next */
        y(w) { if (this.empty) return 0; const i = this.row(w), a = this.edge(i); return a + (this.edge(i + 1) - a) * Math.min(1, Math.max(0, (w - this.first[i]) / this.count(i))); }
        word(y) { if (this.empty) return 0; let i = 0; while (i + 1 < this.first.length && this.edge(i + 1) <= y) i++; const a = this.edge(i); return this.first[i] + this.count(i) * Math.min(1, Math.max(0, (y - a) / (this.edge(i + 1) - a))); }
        /* A steady speed is so many pixels a second all the way, not a different speed for a row of short words */
        perWord() { return this.empty ? 0 : (this.edge(this.first.length) - this.edge(0)) / this.words; }
        top() { return this.empty ? 0 : this.edge(0); }
        bottom() { return this.empty ? 0 : this.edge(this.first.length); }
    }

    class ScriptMotion {
        constructor(now = 0) { this.rows = new Rows([]); this.f = new PaceFollower(); this.f.reset(0, now); this.how = 'voice'; this.held = false; this.t = now; this.wpm = 140; this.s = { y: 0, t: now, a: 0, b: 0 }; this.blend = null; }
        feel(name) { Object.assign(this.f, FEEL[name] || FEEL.normal); }
        /* ---- where it is */
        _steady(t) {
            const s = this.s, u = Math.max(0, t - s.t), r = Math.min(u, RAMP);
            const y = s.y + s.a * r + (s.b - s.a) * r * r / (2 * RAMP) + (u > RAMP ? s.b * (u - RAMP) : 0);
            return Math.min(this.rows.bottom(), Math.max(this.rows.top(), y));
        }
        _speed(t) { const s = this.s, u = Math.max(0, t - s.t); return u >= RAMP ? s.b : s.a + (s.b - s.a) * u / RAMP; }
        _raw(t) { return this.how === 'steady' ? this._steady(t) : this.rows.y(Math.max(0, this.f.pos)); }
        y(t) { let y = this._raw(t); const b = this.blend; if (b && t < b.t + BLEND) { const k = Math.max(0, (t - b.t) / BLEND); y += b.d * (1 - k * k * (3 - 2 * k)); } return y; }
        word(t) { return this.how === 'steady' ? this.rows.word(this._steady(t)) : Math.max(0, this.f.pos); }
        /* Time goes by, in even steps, so that what was drawn ahead is what happens */
        to(t) {
            if (this.how !== 'voice') { this.t = Math.max(this.t, t); return; }
            while (this.t + STEP <= t) {
                this.t += STEP;
                if (this.held) { this.f.v *= 0.85; this.f.pos += this.f.v * STEP; this.f.now = this.t; } else this.f.tick(this.t);
            }
        }
        /* Do something that would make it jump, and take the jump out of it */
        _smoothly(t, change) { this.to(t); const y = this.y(t); this.blend = null; change(); const d = y - this._raw(t); this.blend = Math.abs(d) > 0.5 ? { t, d } : null; }
        /* ---- what happens to it */
        layout(rows, t) { this.to(t); const w = this.word(t); this.rows = rows; this.blend = null; if (this.how === 'steady') { this.s.y = rows.y(w); this.s.t = t; this.s.a = this.s.b = this._want(); } }
        place(word, t) { this.t = t; this.blend = null; this.f.reset(word, t); this.s = { y: this.rows.y(word), t, a: 0, b: this._want() }; }
        go(word, t) { this._smoothly(t, () => { this.f.reset(word, t); this.t = t; this.s = { y: this.rows.y(word), t, a: this.s.b, b: this._want() }; }); }
        hear(word, on, t, age = 0) {
            if (this.how !== 'voice' || this.held) return;
            this.to(t);
            if (on === 'voice') this.f.voiceOnly(t - age); else this.f.hear(word, t - age, !on);
        }
        _want() { return this.how === 'steady' && !this.held ? this.wpm / 60 * this.rows.perWord() : 0; }
        _steer(t) { const y = this._steady(t), a = this._speed(t); this.s = { y, t, a, b: this._want() }; }
        choose(how, wpm, held, t) {
            const w = this.word(t);
            if (how !== this.how) {
                this._smoothly(t, () => { const v = this.how === 'voice' ? this.f.v / 1 * this.rows.perWord() : 0; this.how = how; this.held = held; this.wpm = wpm; this.t = t;
                    if (how === 'steady') this.s = { y: this.rows.y(w), t, a: v, b: this._want() }; else { this.f.reset(w, t); } });
                return;
            }
            if (wpm === this.wpm && held === this.held) return;
            this.to(t); const was = this.held; this.wpm = wpm; this.held = held;
            if (how === 'steady') this._steer(t); else if (was && !held) this.f.reset(this.f.pos, t);
        }
        nudge(rows, t) { if (this.how !== 'steady' || this.rows.empty) return; const h = (this.rows.bottom() - this.rows.top()) / this.rows.first.length;
            this._smoothly(t, () => { const a = this._speed(t); this.s = { y: Math.min(this.rows.bottom(), Math.max(this.rows.top(), this._steady(t) + rows * h)), t, a, b: this._want() }; }); }
        /* Another screen's word on where a steady script is: only taken when it is well out, and gently */
        agree(word, t) { if (this.how !== 'steady') return; const y = this.rows.y(word), row = this.rows.edge(1) - this.rows.edge(0); if (Math.abs(y - this._steady(t)) > 0.6 * row) this._smoothly(t, () => { const a = this._speed(t); this.s = { y, t, a, b: this._want() }; }); }
        /* The same, for a screen somebody reads from: it goes a little faster or slower until it agrees, and never hops.
           null: nobody says any more, so back to the speed as set */
        lean(word, t) {
            if (this.how !== 'steady' || this.held || this.rows.empty) return;
            if (word === null) { this._steer(t); return; }
            const want = this._want(), row = Math.abs(this.rows.edge(1) - this.rows.edge(0)), off = this.rows.y(word) - this._steady(t);
            if (Math.abs(off) > 3 * row) { this.agree(word, t); return; }
            this._steer(t); this.s.b = Math.abs(off) < 0.1 * row ? want : Math.min(1.35 * want, Math.max(0.65 * want, want + off / 5));
        }
        /* ---- the seconds ahead: [seconds from t, y] ... Ends where it stands still. */
        ahead(t, secs = 3, every = 1 / 20) {
            this.to(t); const out = [[0, this.y(t)]];
            if (this.how === 'steady') {
                const settle = Math.max(this.s.t + RAMP, this.blend ? this.blend.t + BLEND : 0);
                for (let u = every; t + u < settle; u += every) out.push([u, this.y(t + u)]);
                const from = Math.max(0, settle - t); if (from > 0) out.push([from, this.y(t + from)]);
                if (this.s.b > 0) { const left = (this.rows.bottom() - this.y(t + from)) / this.s.b; if (left > 0.01) out.push([from + left, this.rows.bottom()]); }
                return out;
            }
            const m = Object.assign(Object.create(ScriptMotion.prototype), this); m.f = Object.assign(Object.create(PaceFollower.prototype), this.f, { trail: this.f.trail.slice(), glide: this.f.glide && { ...this.f.glide } });
            let still = 0;
            for (let u = every; u <= secs + 1e-6; u += every) { m.to(t + u); const y = m.y(t + u); still = Math.abs(y - out[out.length - 1][1]) < 0.02 && !this.f.glide ? still + 1 : 0; out.push([u, y]); if (still > 8) break; }
            return out;
        }
    }

    /* The prompter: the text is moved by the browser's compositor. put(y) gives the transform for a place y. */
    class Glider {
        constructor(el, put) { this.el = el; this.put = put; this.m = new ScriptMotion(this.now()); this.anim = null; this.timer = null; this.on = false; }
        now() { return performance.now() / 1000; }
        draw() {
            clearTimeout(this.timer);
            if (!this.on) return;
            const t = this.now(), keys = this.m.ahead(t), secs = keys[keys.length - 1][0], old = this.anim;
            if (secs <= 0) { this.el.style.transform = this.put(keys[0][1]); this.anim = null; }
            else {
                this.anim = this.el.animate(keys.map(([u, y]) => ({ offset: u / secs, transform: this.put(y) })), { duration: secs * 1000, fill: 'both', easing: 'linear' });
                this.anim.startTime = t * 1000;
                this.el.style.transform = this.put(keys[keys.length - 1][1]);
                if (this.m.how === 'voice' && secs > 2.9) this.timer = setTimeout(() => this.draw(), 2200);
            }
            if (old) old.cancel();
        }
        stop() { this.on = false; clearTimeout(this.timer); if (this.anim) this.anim.cancel(); this.anim = null; }
    }

    /* A page that scrolls (the remote): the same movement, drawn a frame at a time. scroll(y) puts it there. */
    class Roller {
        constructor(scroll) { this.scroll = scroll; this.m = new ScriptMotion(this.now()); this.on = false; this.raf = null; this.last = null; this.rest = 0; }
        now() { return performance.now() / 1000; }
        draw() { this.rest = 0; if (this.on && this.raf === null) this.raf = requestAnimationFrame(() => this.frame()); }
        frame() {
            this.raf = null; if (!this.on) return;
            const t = this.now(); this.m.to(t); const y = this.m.y(t);
            if (this.last === null || Math.abs(y - this.last) > 0.05) { this.scroll(y); this.last = y; this.rest = 0; } else this.rest++;
            if (this.rest < 120) this.raf = requestAnimationFrame(() => this.frame());
        }
        stop() { this.on = false; if (this.raf !== null) cancelAnimationFrame(this.raf); this.raf = null; this.last = null; }
    }
    Object.assign(root, { ScriptRows: Rows, ScriptMotion, Glider, Roller });
    if (typeof module !== 'undefined') module.exports = { Rows, ScriptMotion };
})(typeof window !== 'undefined' ? window : globalThis);
