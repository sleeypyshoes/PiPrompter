/* Scores the screen of today and the smooth one over the same moments. usage: node score.js events.json...
   events.json: {truth:[[t,word]...], old:[[t,word]...], new:[[t,word,on]...], lines:[first word of each screen line...], seconds} */
const fs = require('fs'), path = require('path');
const { PaceFollower } = require(path.join(__dirname, '../../src/autocue/static/pace.js'));
const q = (x, p) => { x = [...x].sort((a, b) => a - b); return x.length ? x[Math.floor(p * (x.length - 1))] : NaN; };
function lineOf(L, w) { let a = 0, b = L.length - 1; while (a < b) { const m = (a + b + 1) >> 1; L[m] <= w ? a = m : b = m - 1; } return a; }
function yOf(L, w) { const i = lineOf(L, w), n = (L[i + 1] ?? L[i] + 8) - L[i]; return i + Math.min(1, (w - L[i]) / n); }   // in lines, moving within a line
function play(d, fps = 50) {
    const L = d.lines, f = new PaceFollower(d.opts || {}), out = []; let io = 0, inw = 0, oy = 0, oldw = d.old[0]?.[1] ?? 0;
    f.reset(d.from || 0, 0); oy = lineOf(L, oldw);
    for (let t = 0; t < d.seconds; t += 1 / fps) {
        while (io < d.old.length && d.old[io][0] <= t) oldw = d.old[io++][1];
        while (inw < d.new.length && d.new[inw][0] <= t) { const e = d.new[inw++]; f.hear(e[1], e[0], !e[2]); }
        const target = lineOf(L, oldw); oy += (target - oy) * (1 - Math.exp(-1 / fps / 0.1));
        out.push([t, oy, yOf(L, Math.max(0, f.tick(t))), oldw, f.pos, f.off]);
    }
    return out;
}
function score(d) {
    const fr = play(d), L = d.lines, T = d.truth, r = { old: { e: [], sudden: 0, away: [] }, new: { e: [], sudden: 0, away: [] } };
    let it = 0;
    const st = { old: { y: fr[0][1], hot: 0, out: null }, new: { y: fr[0][2], hot: 0, out: null } }, win = 15;
    fr.forEach((x, n) => {
        while (it < T.length - 1 && T[it + 1][0] <= x[0]) it++;
        const known = T[it][0] <= x[0] && T[it + 1] && T[it + 1][0] - T[it][0] < 1.5 && Math.abs(T[it + 1][1] - T[it][1]) < 6, real = yOf(L, T[it][1]);
        for (const [k, c] of [['old', 1], ['new', 2]]) {
            // a line moves its middle to the mark, so the old screen is right anywhere within its own line
            const e = k === 'old' ? Math.max(0, Math.abs(real - x[c] - .5) - .5) : Math.abs(real - x[c]);
            if (known) r[k].e.push(e);
            const v = n >= win ? (x[c] - fr[n - win][c]) / (win / 50) : 0;             // lines a second over 0.3 s
            if (Math.abs(v) > 1.5) { if (!st[k].hot) r[k].sudden++; st[k].hot = 10; } else if (st[k].hot) st[k].hot--;
            if (known && e > 1.5 && st[k].out === null) st[k].out = x[0];
            if (known && e < 1 && st[k].out !== null) { r[k].away.push(x[0] - st[k].out); st[k].out = null; }
        }
    });
    for (const k of ['old', 'new']) { const a = r[k]; a.mins = d.seconds / 60; }
    return r;
}
module.exports = { play, score, yOf, lineOf };
if (require.main === module) {
    const all = { old: { e: [], sudden: 0, away: [], mins: 0 }, new: { e: [], sudden: 0, away: [], mins: 0 } };
    const show = (n, r) => { for (const k of ['old', 'new']) { const a = r[k]; console.log(n.padEnd(22), k, 'lines from true place: median', q(a.e, .5).toFixed(2), 'p90', q(a.e, .9).toFixed(2), 'p99', q(a.e, .99).toFixed(1), '| over 1.5 lines off', (100 * a.e.filter(x => x > 1.5).length / a.e.length).toFixed(1) + '%', '| sudden moves/min', (a.sudden / a.mins).toFixed(1), '| times lost', a.away.length, 'median back in', q(a.away, .5).toFixed(1) + 's', 'longest', Math.max(0, ...a.away).toFixed(0) + 's'); } };
    for (const f of process.argv.slice(2)) { const d = JSON.parse(fs.readFileSync(f)), r = score(d); if (process.argv.length < 14) show(path.basename(f, '.json'), r); for (const k of ['old', 'new']) { all[k].e = all[k].e.concat(r[k].e); all[k].away.push(...r[k].away); all[k].sudden += r[k].sudden; all[k].mins += r[k].mins; } }
    show('ALL', all);
}
