/* Smooth scrolling at the reader's own pace. What is heard corrects the speed; it does not move the script by itself.
   place: how far down the script the reader is thought to be, in words (a fraction is part of a word).
   Nothing here decides that a line was read: only heard words do that, on the server. */
(function (root) {
    class PaceFollower {
        constructor(o = {}) {
            Object.assign(this, { pace: 2.4, line: 8, lag: 0.55, settle: 1.3, quiet: 1.1, most: 2.1, accel: 5 }, o);
            this.reset(0, 0);
        }
        reset(place, now) {
            this.pos = place; this.v = 0; this.heard = place; this.at = now; this.voice = -9; this.off = false;
            this.trail = []; this.glide = null; this.now = now; this.last = 0;
        }
        /* A place was heard. sure: matched the script. off: speech that is not the script. */
        hear(place, now, off = false) {
            this.voice = now;
            if (off) { this.off = true; return; }
            this.off = false;
            if (place === this.heard) { return; }
            const step = place - this.heard, dt = now - this.at;
            if (step < 0 || step > 12 || dt > 3) this.trail = [];
            this.heard = place; this.at = now;
            this.trail.push([now, place]);
            while (this.trail.length > 2 && now - this.trail[0][0] > 8) this.trail.shift();
            const a = this.trail[0], secs = now - a[0];
            if (secs > 2.5) {
                const seen = Math.min(4.2, Math.max(1.2, (place - a[1]) / secs));
                this.pace += (seen - this.pace) * Math.min(0.25, dt * 0.12);     // the learned pace changes slowly
            }
            // Back on the script somewhere else: one clear move, not a chase
            const gap = this.guess(now) - this.pos;
            if (gap > 2.5 * this.line || gap < -1.2 * this.line) this.glide = { from: this.pos, t0: now, secs: 0.7 };
        }
        voiceOnly(now) { this.voice = now; }
        /* Where the reader probably is now: the last heard place carried on at the learned pace, for a line at most */
        guess(now) {
            if (this.off) return this.heard + 1;
            const run = Math.min(now, this.voice + this.quiet) - this.at + this.lag;
            return this.heard + Math.min(this.line, Math.max(0, run) * this.pace);
        }
        tick(now) {
            const dt = Math.min(0.1, Math.max(0, now - this.now)); this.now = now;
            const want = this.guess(now);
            if (this.glide) {
                const g = this.glide, k = Math.min(1, (now - g.t0) / g.secs), e = k * k * (3 - 2 * k);
                this.pos = g.from + (want - g.from) * e; this.v = this.pace;
                if (k >= 1) this.glide = null;
                return this.pos;
            }
            const moving = !this.off && now - this.voice < this.quiet && want < this.heard + this.line;
            let v = (moving ? this.pace : 0) + (want - this.pos) / this.settle;
            v = Math.max(0, Math.min(this.most * this.pace, v));                  // never backwards, never a rush
            const most = this.accel * dt;
            this.v += Math.max(-most, Math.min(most, v - this.v));
            this.pos += this.v * dt;
            return this.pos;
        }
    }
    root.PaceFollower = PaceFollower;
    if (typeof module !== 'undefined') module.exports = { PaceFollower };
})(typeof window !== 'undefined' ? window : globalThis);
