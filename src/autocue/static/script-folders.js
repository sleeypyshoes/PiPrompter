// Every script here put in folders, and found by its name or by the words in it: for choosing a part's script, on the
// prompter and on the remote. A folder is a project. In no project, it is the folder the file is in, else Unsorted.
// The Archive comes last. Nothing is moved or changed from here.
const ScriptFolders = (() => {
    const by = (a, b) => a.localeCompare(b, 'en', { numeric: true, sensitivity: 'base' });
    const words = q => q.toLowerCase().split(/\s+/).filter(Boolean);
    const FRESH = 30000;        // ms an answer is kept: a script may be written meanwhile
    let last = { q: '', at: 0, found: new Map() }, asked = '', timer = null;

    // Each of the words is somewhere in the text, in any order
    const has = (text, q) => { const t = text.toLowerCase(); return words(q).every(w => t.includes(w)); };

    // place: the folder a script's file is in, "" for none. name: what it is called
    function sort(scripts, projects, groups, current, name, place) {
        const own = [], found = new Map();
        for (const s of scripts) {
            const p = projects.find(x => x.id === s.project), at = place(s);
            if ((p ? p.id : '') === current) { own.push(s); continue; }
            const g = p && groups.find(x => x.id === p.group);
            const [key, called, under, last] = p && p.archived ? ['archive', 'Archive', '', 2] : p ? ['p:' + p.id, p.name, g ? g.name : '', 0] : at ? ['d:' + at, at, '', 0] : ['unsorted', 'Unsorted', '', 1];
            if (!found.has(key)) found.set(key, { key, name: called, under, last, its: [] });
            found.get(key).its.push(s);
        }
        const order = (a, b) => by(name(a), name(b));
        const folders = [...found.values()].sort((a, b) => a.last - b.last || by(a.name, b.name));
        folders.forEach(f => f.its.sort(order));
        return { own: own.sort(order), folders };
    }

    // The line of a script that has the words, once the prompter has looked: then `done` is called, to draw it
    function look(q, done) {
        q = q.trim().toLowerCase();
        if (q.length < 2 || q === asked || (q === last.q && Date.now() - last.at < FRESH)) return;
        asked = q;
        clearTimeout(timer);
        timer = setTimeout(async () => {
            const got = await fetch('/scripts/find?q=' + encodeURIComponent(q)).then(r => r.ok ? r.json() : {}).catch(() => ({}));
            if (asked !== q) return;        // something else was typed since
            asked = '';
            last = { q, at: Date.now(), found: new Map((got.found || []).map(f => [f.source + '/' + f.filename, f.line])) };
            done();
        }, 200);
    }
    const line = (s, q) => (last.q === q.trim().toLowerCase() && last.found.get(s.source + '/' + s.filename)) || '';

    return { has, sort, look, line };
})();
