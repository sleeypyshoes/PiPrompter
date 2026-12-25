// The way back to GORILLAGEAR Studio, on a page's own Home button. The button shows only while Studio is running and this
// device can reach it (GET /studio), so without Studio nothing here changes.
(() => {
    const button = document.getElementById('studio-home');
    if (!button || window.parent !== window) return;
    async function look() {
        if (document.hidden) return;
        const found = await fetch('/studio').then(r => r.ok ? r.json() : {}).catch(() => ({}));
        button.hidden = !found.port;
    }
    button.addEventListener('click', async () => {
        const found = await fetch('/studio', { method: 'POST' }).then(r => r.ok ? r.json() : {}).catch(() => ({}));
        if (found.shown) return;            // its own window came forward
        if (found.port) location.href = `http://${location.hostname}:${found.port}/`;
        else look();                        // closed in the meantime
    });
    look();
    setInterval(look, 10000);
    document.addEventListener('visibilitychange', look);
})();
