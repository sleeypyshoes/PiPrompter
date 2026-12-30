// Shown as a section of GORILLAGEAR Studio's own page: Studio opens this page in a frame it has named "studio". It is loaded
// first, so that every other script can ask window.IN_STUDIO. Studio's page has the menu, the full screen button and the updates,
// so this one leaves those out ("in-studio" on the page). While another section is looked at the frame stays, unseen: the page
// then rests exactly as in a browser tab that isn't in front, and a controller is not for it.
//
// Studio also has the one Settings for everything. With ?settings= this page is only its own settings, one entry of them at a
// time, inside Studio's ("only-settings" on the page). Its README says what the two tell each other, under "One Settings".
(() => {
  "use strict";
  window.IN_STUDIO = window.parent !== window && window.name === "studio";
  window.ONLY_SETTINGS = window.IN_STUDIO && new URLSearchParams(location.search).has("settings");
  if (!window.IN_STUDIO) return;
  const page = document.documentElement, only = window.ONLY_SETTINGS;
  page.classList.add("in-studio");
  page.classList.toggle("only-settings", only);
  const really = (name) => Object.getOwnPropertyDescriptor(Document.prototype, name).get.bind(document);
  const hidden = really("hidden"), state = really("visibilityState"), pads = navigator.getGamepads?.bind(navigator);
  const tell = (message) => window.parent.postMessage(message, "*");
  let away = false, ready = false, waiting = "", one = false, mine = null, height = -1;
  const shows = (go) => document.dispatchEvent(new CustomEvent("studio-shows", { detail: go }));
  // Studio can say what to show before the page has started. It is kept until this is called, once the page has.
  window.studioReady = () => { ready = true; if (waiting && !away) shows(waiting); waiting = ""; };
  // Studio's Settings, at one of its entries and, if named, at a setting there. False with a Studio that hasn't the one for all
  window.toStudioSettings = (settings, find = "") => { if (one) tell({ type: "studio-open", settings, find }); return one; };

  // Alt+Enter is full screen, on every page of Studio. All of Studio goes, not only this part of it, so Studio is asked. It comes
  // before the page's own keys and presses nothing: not the button that has the focus, nor a new line where something is typed
  window.studioFull = () => tell({ type: "studio-full" });
  addEventListener("keydown", (e) => {
    if (e.key !== "Enter" || !e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
    e.preventDefault();
    e.stopImmediatePropagation();
    if (!e.repeat) window.studioFull();
  }, true);

  // Studio's own window is an Edge or Chrome window, which would open web pages in itself. There Studio has them opened in the
  // browser that the person uses. In a browser's tab, and with a Studio from before this, they open as from any page.
  let links = false;
  const usual = window.open.bind(window);
  const handOver = (url) => {
    let to;
    try { to = new URL(url, location.href); } catch { return false; }
    if (!links || !/^https?:$/.test(to.protocol)) return false;
    tell({ type: "studio-link", url: to.href });
    return true;
  };
  window.open = (url, name = "_blank", ...how) => (url && name === "_blank" && handOver(url) ? null : usual(url, name, ...how));
  document.addEventListener("click", (e) => {
    const a = e.target.closest?.("a[target=_blank]");
    if (a && !e.defaultPrevented && handOver(a.href)) e.preventDefault();
  });

  // ---- only settings. use: root, the box that holds them; has, a list of { entry, name, words } for Studio's search;
  // show(entry); find(name), the element of one; over(), whether something lies over the page and needs room
  const measure = () => {
    const now = Math.ceil(Math.max(mine.root.getBoundingClientRect().height, mine.over?.() ? 620 : 0));
    if (now !== height) tell({ type: "studio-settings", height: height = now });
  };
  window.studioAt = (el) => { if (el) tell({ type: "studio-settings", at: el.getBoundingClientRect().top + scrollY }); };
  const settle = (entry, find) => {
    mine.show(entry);
    measure();
    if (find) setTimeout(() => window.studioAt(mine.find(find)), 250);
  };
  let asked = null;
  window.giveStudioSettings = (use) => {
    if (!only) return;
    mine = use;
    if (asked) settle(...asked);
    tell({ type: "studio-settings", has: use.has });
    new ResizeObserver(measure).observe(use.root);
    new MutationObserver(measure).observe(document.body, { subtree: true, attributes: true, attributeFilter: ["hidden", "class"] });
  };

  Object.defineProperty(document, "hidden", { get: () => away || hidden() });
  Object.defineProperty(document, "visibilityState", { get: () => (away ? "hidden" : state()) });
  if (pads) navigator.getGamepads = () => (away || only ? [] : pads());
  addEventListener("message", (e) => {
    if (e.source !== window.parent) return;
    if (e.data?.type === "studio-view") {       // which of a page as tall as its settings can be seen: what lies over it goes there
      page.style.setProperty("--seen-top", `${Number(e.data.top) || 0}px`);
      page.style.setProperty("--seen-height", `${Number(e.data.height) || 0}px`);
      return;
    }
    if (e.data?.type !== "studio") return;
    const was = away;
    away = e.data.shown === false;
    if (was !== away) document.dispatchEvent(new Event("visibilitychange"));
    if ("links" in e.data) links = e.data.links === true;
    if (e.data.settings) { one = true; page.classList.add("one-settings"); }
    if (only) {
      if (away) return;
      asked = [String(e.data.settings || ""), String(e.data.find || "")];
      if (mine) settle(...asked);
      return;
    }
    const go = String(e.data.go || "");
    if (away) waiting = ""; else if (ready) shows(go); else waiting = go || waiting;
  });
})();
