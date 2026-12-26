// Shown as a section of GORILLAGEAR Studio's own page: Studio opens this page in a frame it has named "studio". It is loaded
// first, so that every other script can ask window.IN_STUDIO. Studio's page has the menu, the full screen button and the updates,
// so this one leaves those out ("in-studio" on the page). While another section is looked at the frame stays, unseen: the page
// then rests exactly as in a browser tab that isn't in front, and a controller is not for it.
(() => {
  "use strict";
  window.IN_STUDIO = window.parent !== window && window.name === "studio";
  if (!window.IN_STUDIO) return;
  document.documentElement.classList.add("in-studio");
  const really = (name) => Object.getOwnPropertyDescriptor(Document.prototype, name).get.bind(document);
  const hidden = really("hidden"), state = really("visibilityState"), pads = navigator.getGamepads?.bind(navigator);
  let away = false;
  Object.defineProperty(document, "hidden", { get: () => away || hidden() });
  Object.defineProperty(document, "visibilityState", { get: () => (away ? "hidden" : state()) });
  if (pads) navigator.getGamepads = () => (away ? [] : pads());
  addEventListener("message", (e) => {
    if (e.source !== window.parent || e.data?.type !== "studio") return;
    const was = away;
    away = e.data.shown === false;
    if (was !== away) document.dispatchEvent(new Event("visibilitychange"));
    if (!away) document.dispatchEvent(new CustomEvent("studio-shows", { detail: String(e.data.go || "") }));
  });
})();
