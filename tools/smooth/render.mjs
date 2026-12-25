/* Makes the side-by-side video: every frame is drawn for its exact moment, so nothing depends on how fast this PC is.
   usage: node render.mjs <clips.json> <out.mp4> . clips.json: [{events, from, to, title}] */
import { spawn, execFileSync } from 'node:child_process'; import fs from 'node:fs'; import path from 'node:path'; import os from 'node:os'; import { pathToFileURL, fileURLToPath } from 'node:url';
const here = path.dirname(fileURLToPath(import.meta.url)), [cf, out] = process.argv.slice(2), clips = JSON.parse(fs.readFileSync(cf)), FPS = 30, N = 5;
const work = fs.mkdtempSync(path.join(os.tmpdir(), 'smooth-')); fs.copyFileSync(path.join(here, 'page.html'), path.join(work, 'page.html')); fs.copyFileSync(path.join(here, '../../src/autocue/static/pace.js'), path.join(work, 'pace.js'));
const jobs = []; for (const [c, k] of clips.map((c, i) => [c, i])) for (let n = 0; n < Math.round((c.to - c.from) * FPS); n++) jobs.push([k, c.from + n / FPS]);
const edge = 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe', kids = [];
async function worker(i) {
    const prof = path.join(work, 'e' + i), p = spawn(edge, ['--headless=new', '--remote-debugging-port=0', `--user-data-dir=${prof}`, '--window-size=1920,1080', '--hide-scrollbars', '--no-first-run', '--force-device-scale-factor=1', 'about:blank'], { stdio: 'ignore' }); kids.push(p);
    let port; for (let k = 0; k < 100 && !port; k++) { await new Promise(r => setTimeout(r, 100)); try { port = fs.readFileSync(path.join(prof, 'DevToolsActivePort'), 'utf8').split('\n')[0]; } catch { } }
    const tab = (await (await fetch(`http://127.0.0.1:${port}/json`)).json()).find(t => t.type === 'page'), ws = new WebSocket(tab.webSocketDebuggerUrl); await new Promise(r => ws.onopen = r);
    let id = 0; const wait = new Map(); ws.onmessage = m => { const d = JSON.parse(m.data); if (d.id) { wait.get(d.id)(d); wait.delete(d.id); } };
    const send = (method, params = {}) => new Promise(r => { wait.set(++id, r); ws.send(JSON.stringify({ id, method, params })); });
    const run = async e => { const r = await send('Runtime.evaluate', { expression: e, awaitPromise: true }); if (r.result?.exceptionDetails) throw new Error(JSON.stringify(r.result.exceptionDetails).slice(0, 400)); };
    await send('Emulation.setDeviceMetricsOverride', { width: 1920, height: 1080, deviceScaleFactor: 1, mobile: false });
    await send('Page.navigate', { url: pathToFileURL(path.join(work, 'page.html')).href }); await new Promise(r => setTimeout(r, 900));
    let at = -1; for (let n = Math.floor(i * jobs.length / N); n < Math.floor((i + 1) * jobs.length / N); n++) {
        const [k, t] = jobs[n]; if (k !== at) { await run(`setup(${fs.readFileSync(clips[k].events, 'utf8')})`); at = k; }
        await run(`show(${t},${JSON.stringify(clips[k].title)},${JSON.stringify(clips[k].sub || '')})`);
        const s = await send('Page.captureScreenshot', { format: 'jpeg', quality: 92 }); fs.writeFileSync(path.join(work, `f${String(n).padStart(5, '0')}.jpg`), Buffer.from(s.result.data, 'base64'));
    }
    ws.close(); p.kill();
}
try {
    await Promise.all([...Array(N).keys()].map(worker));
    const silent = clips.every(c => c.silent), inp = [], f = []; if (!silent) clips.forEach((c, i) => { const wav = c.wav || JSON.parse(fs.readFileSync(c.events)).wav; inp.push('-ss', String(c.from), '-t', String(c.to - c.from), '-i', wav); f.push(`[${i + 1}:a]aresample=48000,afade=t=in:d=0.1,afade=t=out:st=${c.to - c.from - 0.15}:d=0.15[a${i}]`); });
    execFileSync('ffmpeg', ['-y', '-loglevel', 'error', '-framerate', String(FPS), '-i', path.join(work, 'f%05d.jpg'), ...inp, ...(silent ? [] : ['-filter_complex', f.join(';') + ';' + clips.map((_, i) => `[a${i}]`).join('') + `concat=n=${clips.length}:v=0:a=1,loudnorm=I=-16:TP=-1.5[a]`, '-map', '0:v', '-map', '[a]']), '-c:v', 'libx264', '-crf', '20', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '160k', '-movflags', '+faststart', out]);
    console.log(out, jobs.length, 'frames', (fs.statSync(out).size / 1e6).toFixed(1) + ' MB');
} finally { kids.forEach(k => { try { k.kill(); } catch { } }); await new Promise(r => setTimeout(r, 800)); try { fs.rmSync(work, { recursive: true, force: true }); } catch { } }
