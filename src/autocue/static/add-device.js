// "Add a device": what another phone, tablet or computer needs to come in, large enough to read across a room. It lies over the whole
// page, only ever after a press, and goes again by itself. The SAME FILE in PiPrompter and Multicam: change both. Studio has its own.
//   AddDevice.open({ look, still, stay })
//   look():  a promise of { asks, pin, address, qr, can, note }. can is { words, do } where other devices can't come in yet and this one
//            may change that, or null. note is said in place of it all
//   still(): false once it has to make way, such as for a read or for a device that is asking
//   stay:    after its time only the PIN goes, and "Show it again" stays. Without it the whole of it goes, as on the prompter's glass
(() => {
  "use strict";
  const SHOWN = 60;     // seconds
  // The one typed-in colour is the white behind the code: a phone's camera needs it, whatever the theme
  const STYLE = `
.addd{box-sizing:border-box;width:100vw;height:100vh;height:100dvh;max-width:none;max-height:none;margin:0;border:0;padding:clamp(14px,3vh,60px) clamp(16px,4vw,90px);background:var(--gg-bg);color:var(--gg-text);font:clamp(16px,2.2vh,34px)/1.45 var(--gg-font);overflow:auto;container-type:inline-size;user-select:text;-webkit-user-select:text}
.addd[open]{display:flex;flex-direction:column;gap:clamp(10px,2.5vh,40px)} .addd :is(h1,h2,p){margin:0;font-family:inherit;color:inherit}
.addd-top{display:flex;align-items:center;justify-content:space-between;gap:16px} .addd h1{font-size:clamp(28px,5vh,70px);font-weight:700;line-height:1.1}
.addd button{min-height:48px;padding:0 1.2em;border:0;border-radius:12px;background:var(--gg-raised);color:var(--gg-text);font:600 1em var(--gg-font);cursor:pointer;flex:none} .addd button.on{background:var(--gg-accent);color:var(--gg-on-accent)}
.addd button:focus-visible{outline:3px solid var(--gg-focus);outline-offset:3px}
.addd-steps{flex:1;display:grid;grid-template-columns:minmax(0,2fr) minmax(0,3fr);gap:clamp(12px,2.5vw,50px)}
.addd section{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:clamp(8px,2vh,30px);padding:clamp(12px,3vh,50px);border-radius:20px;background:var(--gg-panel);text-align:center;min-width:0}
.addd h2{display:flex;align-items:center;gap:12px;font-size:clamp(18px,3.4vh,50px);font-weight:700;line-height:1.2} .addd h2 i{flex:none;display:grid;place-items:center;width:1.7em;height:1.7em;border-radius:50%;background:var(--gg-accent);color:var(--gg-on-accent);font-size:.75em;font-style:normal}
.addd img{width:min(100%,38vh);aspect-ratio:1;border-radius:14px;background:#fff} .addd b{font-size:1.15em;overflow-wrap:anywhere} .addd .m{color:var(--gg-muted)}
.addd output{font-weight:800;font-variant-numeric:tabular-nums;line-height:1;letter-spacing:.06em;margin-right:-.06em;white-space:nowrap;font-size:min(42vh,calc(50cqw/(var(--len)*.68)))}
.addd-say{flex:1;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:16px;text-align:center} .addd-say p{max-width:40ch}
@container (max-width:700px){.addd-steps{grid-template-columns:minmax(0,1fr);grid-template-rows:auto 1fr}.addd img{width:min(60cqw,30vh)}.addd h1{font-size:28px}.addd h2{font-size:19px}.addd section:first-child{gap:8px;padding:12px}.addd output{font-size:min(22vh,calc(82cqw/(var(--len)*.72)))}}`;
  const esc = (t) => String(t ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
  let up = null;

  function open({ look, still = () => true, stay = true }) {
    if (up) return;
    if (!document.getElementById("addd-style")) document.head.append(Object.assign(document.createElement("style"), { id: "addd-style", textContent: STYLE }));
    const box = document.createElement("dialog");
    box.className = "addd";
    box.setAttribute("aria-label", "Add a device");
    let d = null, problem = "", until = 0;
    const seconds = () => Math.max(0, Math.ceil((until - Date.now()) / 1000));
    const leaving = () => `Hides in ${seconds()} second${seconds() === 1 ? "" : "s"}`;
    const step = (n, title, inside) => `<section><h2><i>${n}</i>${title}</h2>${inside}</section>`;
    const say = (title, text, button = "") => `<div class="addd-say">${title ? `<h2>${title}</h2>` : ""}<p${title ? ' class="m"' : ' role="status"'}>${text}</p>${button}</div>`;

    function inside() {
      if (problem) return say("", esc(problem), '<button data-add="again" class="on">Try again</button>');
      if (!d) return say("", "One moment");
      if (d.note) return say("", esc(d.note));
      if (d.can) return say("Other devices can’t come in yet", "Let phones, tablets and computers on this Wi-Fi in.", `<button data-add="can" class="on">${esc(d.can.words)}</button>`);
      if (!d.address) return say("This machine isn’t on a network", "Join it to your Wi-Fi first, then try again.");
      const pin = !d.asks ? step(2, "No PIN needed", '<p class="m">Anyone on this Wi-Fi can come in.</p>')
        : d.pin ? step(2, "Enter this PIN", `<output style="--len:${d.pin.length}" aria-label="PIN ${d.pin.split("").join(" ")}">${esc(d.pin)}</output><p class="m" data-left>${leaving()}</p>`)
        : d.gone ? step(2, "Enter the PIN", '<p class="m">It’s hidden again, so that it isn’t left on show.</p><button data-add="again" class="on">Show it again</button>')
        : step(2, "The PIN needs setting again", '<p class="m">Until then no other device can get in. Set one in Settings.</p>');
      return `<div class="addd-steps">${step(1, "Scan this on the new device", `<img alt="Code that opens it" src="${esc(d.qr)}"><p>Or type <b>${esc(d.address)}</b></p><p class="m">It has to be on the same Wi-Fi.</p>`)}${pin}</div>`;
    }
    function draw() {
      box.innerHTML = `<div class="addd-top"><h1>Add a device</h1><button data-add="close">Done</button></div>${inside()}`;
      (box.querySelector("[data-add].on") || box.querySelector("[data-add=close]")).focus();
    }
    async function read() {
      d = null; problem = ""; draw();
      try { d = await look(); } catch (e) { problem = e.message || "Something went wrong. Try again."; }
      until = Date.now() + SHOWN * 1000;
      if (up === box) draw();
    }
    const hide = () => { if (!stay) box.close(); else if (d?.pin) { d.pin = ""; d.gone = true; draw(); } };
    const clock = setInterval(() => {
      if (!still()) { box.close(); return; }
      if (!until) return;
      if (!seconds()) { until = 0; hide(); return; }
      const left = box.querySelector("[data-left]");
      if (left) left.textContent = leaving();
    }, 250);
    const away = () => { if (document.hidden) hide(); };
    // The page's own keys have to wait: a space would start a script
    const keys = (e) => { e.stopImmediatePropagation(); if (e.type === "keydown" && (e.key === "Escape" || e.key === "Backspace")) { e.preventDefault(); box.close(); } };
    const KINDS = ["keydown", "keyup", "keypress"];
    box.addEventListener("click", async (e) => {
      const what = e.target.closest("[data-add]")?.dataset.add;
      if (what === "close") box.close();
      if (what === "again") read();
      if (what === "can") { try { await d.can.do(); await read(); } catch (err) { problem = err.message; draw(); } }
    });
    box.addEventListener("close", () => {
      clearInterval(clock);
      KINDS.forEach((k) => removeEventListener(k, keys, true));
      document.removeEventListener("visibilitychange", away);
      box.remove();
      up = null;
    });
    KINDS.forEach((k) => addEventListener(k, keys, true));
    document.addEventListener("visibilitychange", away);
    document.body.append(box);
    up = box;
    box.showModal();
    read();
  }

  window.AddDevice = { open, close: () => up?.close(), isOpen: () => !!up, press: () => (up?.contains(document.activeElement) ? document.activeElement : up?.querySelector("[data-add]"))?.click() };
})();
