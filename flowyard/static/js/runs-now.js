// SPDX-License-Identifier: AGPL-3.0-or-later
// Settings → Runs (loaded with defer after app.js): the card Running now is asked for again every few seconds (plan 97), until its tick
// is gone. Nothing changes out of sight, under an open dialog, or while somebody is in the form below, which a new row would move. Only
// what differs is put in, so a press on its way, chosen text and the focus stay. Without JavaScript the card has a link that loads it again.
(() => {
  const EVERY = 3000; // ms; more while the server does not answer
  const AWAY = 15000;
  const MADE_OF_PARTS = ["DIV", "TABLE", "TBODY", "TR"]; // compared part by part, all else as a whole
  const card = document.querySelector("[data-runs-now]");
  const follows = document.querySelector("[data-runs-follow]");
  if (!card || !follows) return;
  let timer = null;
  let asking = false;
  withoutLinks(card);
  const rests = () => !follows.checked || document.hidden || !!document.querySelector("dialog[open]")
    || !!document.activeElement?.closest(".form-card");

  function later(wait) {
    window.clearTimeout(timer);
    if (!asking && !rests()) timer = window.setTimeout(look, wait);
  }

  async function look() {
    asking = true;
    const wait = await ask().catch(() => AWAY);
    asking = false;
    if (wait) later(wait);
  }

  // How long until the next question; nothing once nobody is signed in.
  async function ask() {
    const answer = await fetch("/settings/runs/now");
    if (answer.redirected || answer.status === 401 || answer.status === 403) return null;
    if (!answer.ok) throw new Error(String(answer.status));
    const fresh = new DOMParser().parseFromString(`<div>${await answer.text()}</div>`, "text/html").body.firstElementChild;
    if (!rests()) put(withoutLinks(fresh));
    return EVERY;
  }

  // Without those for a browser that runs no script, which the two parsers read each in its own way: nothing would be the same.
  function withoutLinks(part) {
    for (const link of part.querySelectorAll("noscript")) link.remove();
    return part;
  }

  function put(fresh) {
    const focused = card.contains(document.activeElement) ? document.activeElement : null;
    become(card, fresh);
    if (focused && !focused.isConnected) card.focus({ preventScroll: true }); // its run has ended
  }

  // `old` becomes as `fresh` is, part by part.
  function become(old, fresh) {
    const had = partsOf(old);
    const parts = partsOf(fresh);
    for (const [name, part] of had) if (!parts.has(name)) part.remove();
    [...parts].forEach(([name, part], index) => {
      const now = had.has(name) ? renewed(had.get(name), part) : part;
      if (old.children[index] !== now) old.insertBefore(now, old.children[index] ?? null);
    });
  }

  // By name: its id, its run, or its place.
  function partsOf(whole) {
    const nameOf = (part, index) => part.id || part.dataset.runNow || `${part.tagName} ${index}`;
    return new Map([...whole.children].map((part, index) => [nameOf(part, index), part]));
  }

  // What stands in the place of `old` from now on: itself, where it is as `fresh` or can become so, else `fresh`.
  function renewed(old, fresh) {
    if (old.isEqualNode(fresh)) return old;
    if (MADE_OF_PARTS.includes(fresh.tagName)) {
      become(old, fresh);
      return old;
    }
    old.replaceWith(fresh);
    return fresh;
  }

  document.addEventListener("visibilitychange", () => later(0));
  document.addEventListener("close", () => later(0), true); // of a dialog: it does not bubble
  document.addEventListener("focusout", () => window.setTimeout(() => later(EVERY))); // the next one has the focus by then
  follows.addEventListener("change", () => later(0));
  later(EVERY);
})();
