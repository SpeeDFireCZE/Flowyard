// SPDX-License-Identifier: AGPL-3.0-or-later
// Unsaved work kept on the server as it is made: a person's changes of a workflow (App.vue) and a step being made
// (maker/Maker.vue). What changed goes `delay` ms after the last change, one call at a time. A call that fails is tried
// again by itself every `again` ms and the page is told how it stands, so nobody leaves work behind that they think is
// kept (audit of 24. 12. 2026: the session ended, and an hour of work was lost without a word).
//
// read(): what there is to keep; null when there is nothing (the content is as saved), and what the server holds goes.
// keep(data, page), drop(page): the calls, answered {status, body}. `page`: {revision, knows}, the number this page gives
//   the call and the server's name of what it holds as far as the page knows (`body.revision` of keep's answer; null:
//   nothing). 409: something else is there.
// onState({name, status, body}): "kept", "changed" (its call comes), "keeping", "failed" (`status`, `body`: what the
//   server answered, 0 when it did not), "elsewhere" (another page keeps its own work there: nothing goes until
//   takeOver()).
export function createKeeper({ read, keep, drop = null, knows = null, delay, again = 5000, onState = () => {},
  onKept = () => {} }) {
  const textOf = (data) => (data === null ? null : JSON.stringify(data));
  let known = knows;  // the server's name of what it holds
  let last = 0;  // the last number given
  let kept = knows === null ? null : textOf(read()) ?? "";  // what it holds, as text ("": something nobody needs)
  let state = { name: "kept", status: 0, body: null };
  let failures = 0;  // one after another
  let waiting = false;  // a change no call has taken yet
  let held = false;
  let timer = null;
  let flight = null;
  let theirs = null;  // the name of another page's work

  function tell(name, { status = 0, body = null } = {}) {
    state = { name, status, body };
    onState(state);
  }

  const refused = () => ["failed", "elsewhere"].includes(state.name);

  function next() {
    last += 1;
    return { revision: last, knows: known };
  }

  async function once() {
    waiting = false;
    const data = read();
    const text = textOf(data);
    if (text === kept) {
      tell("kept");
      return;
    }
    tell("keeping");
    const answer = await (data === null ? drop(next()) : keep(data, next())).catch(() => ({}));
    failures += 1;
    if (answer.status === 409) {
      theirs = answer.body?.revision ?? null;
      tell("elsewhere");
    } else if (answer.status >= 200 && answer.status < 300) {
      known = data === null ? null : answer.body.revision;
      kept = text;
      failures = 0;
      if (data !== null) onKept(answer.body);
      tell(waiting ? "changed" : "kept");
    } else {
      tell("failed", answer);
    }
    if (refused()) waiting = true;
  }

  function run() {
    clearTimeout(timer);
    if (flight || held || !waiting || state.name === "elsewhere") return flight;
    flight = once().finally(() => {
      flight = null;
      // again and again, ever less often; what is too large (413) only once it changes
      if (state.name !== "failed") run();
      else if (state.status !== 413 && !held) timer = setTimeout(run, Math.min(again * 2 ** (failures - 1), 60000));
    });
    return flight;
  }

  return {
    changed() {
      waiting = true;
      if (state.name === "elsewhere") return;
      if (state.name !== "failed") tell("changed");
      clearTimeout(timer);
      timer = setTimeout(run, delay);
    },
    // Everything kept now: whether it is (false when it is refused, or another page's work is there).
    async flush() {
      if (textOf(read()) !== kept) waiting = true;  // changed, and not told yet
      do await (flight || run());
      while (flight || (waiting && !held && !refused()));  // during a save release() sends it
      return state.name === "kept";
    },
    // A save begins: what is on its way lands first and nothing more goes until release(). The numbers the save sends:
    // it ends the work this page keeps, never another one's.
    async hold() {
      held = true;
      clearTimeout(timer);
      while (flight) await flight;
      return next();
    },
    // The save is over; `ended`: what was kept went with it.
    release(ended) {
      held = false;
      if (ended) {
        known = null;
        kept = null;
        waiting = false;
        failures = 0;
        tell("kept");
      } else if (waiting) run();
    },
    // This page's work in place of the other one's.
    takeOver() {
      known = theirs;
      waiting = true;
      tell("changed");
      return run();
    },
    // What a page that is being left still has to send, null when all is kept: {data, page} (data null: what the server
    // holds goes); `asks`: it would not be taken, so the person is asked before they leave; `flying`: a call is on its way.
    leaving() {
      const data = read();
      if (!flight && textOf(data) === kept) return null;
      return { data, page: next(), asks: data !== null && refused(), flying: Boolean(flight) };
    },
  };
}

// Whether a closing page may send `body` (keepalive): a browser takes at most 64 KiB, counted in bytes; Czech text or an
// emoji takes more than one (review of 7. 12.).
const KEEPALIVE_MOST = 60000;
export function fitsLeaving(body) {
  return new Blob([JSON.stringify(body)]).size <= KEEPALIVE_MOST;
}

// A page with work of a keeper (`keeper()`: null while there is none) as it is left or hidden: what is not kept yet goes
// by `send(what, keepalive)`, and the browser asks when that cannot be: refused so far, too large, or what no call takes
// (`unkept()`). `before(stays)`: a field typed into but not left yet makes its change now (review of plan 09, I2); `stays`:
// the page is only hidden.
// `inOrder`: the server takes one call after another only, so one more beside the one on its way may be lost: it asks.
export function guardLeaving({ keeper, send, unkept = () => false, before = () => {}, inOrder = false }) {
  let gone = null;  // what went last: not once more as the page closes
  function go(asking) {
    if (unkept()) asking?.();
    const left = keeper()?.leaving();
    if (!left) return;
    const fits = left.data === null || fitsLeaving(left.data);
    if (left.asks || !fits || (inOrder && left.flying)) asking?.();
    const text = JSON.stringify(left.data);
    if (!fits || text === gone) return;
    gone = text;
    send(left);
  }
  window.addEventListener("beforeunload", (event) => {
    before();
    go(() => {
      event.preventDefault();
      event.returnValue = "";  // the browser asks with its own words
    });
  });
  window.addEventListener("pagehide", () => go());
  document.addEventListener("visibilitychange", () => {  // the page stays (a phone switched to another app): a usual call
    if (document.visibilityState !== "hidden") return;
    before(true);
    keeper()?.flush();
  });
}
