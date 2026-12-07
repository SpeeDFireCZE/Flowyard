// SPDX-License-Identifier: AGPL-3.0-or-later
// A person's unsaved changes of a workflow, kept as a draft on the server (the owner, 7. 12.: leave a workflow being
// worked on without saving it to UAT or production, and find it as it was). changed() after each change: `delay` ms
// after the last one the newest content is kept, one call at a time; back as saved (Undo to the saved content) the
// draft goes, if there was one. saved(): a save or Discard ended the draft on the server, nothing waits any more; a
// draft already on its way is taken back once it lands (review of 7. 12.: it came back on the next open); it answers
// when every call is done. holds(): whether the server holds a draft now (the page being left drops it when the
// content is back as saved; it keeps the content it shows itself: App.vue, onLeave).
export function createDraftKeeper({ keep, discard, delay, hadDraft = false }) {
  let timer = null;
  let waiting = null;  // {dirty, content, base}
  let there = hadDraft;  // whether the server holds a draft now
  let flight = Promise.resolve();
  let round = 0;  // one more with each save: what went before it does not stay

  function run() {
    timer = null;
    const next = waiting;
    waiting = null;
    if (!next) return;
    const started = round;
    flight = flight.then(async () => {
      if (started !== round) return;  // saved before it went
      if (next.dirty) {
        const answer = await keep(next.content, next.base).catch(() => ({ status: 0 }));
        if (answer.status === 200 && started !== round) {
          await discard().catch(() => null);  // landed after the save: take it back
        } else if (answer.status === 200) {
          there = true;
        } else if (!waiting) waiting = next;  // tried again with the next change, or as the page is left
      } else if (there) {
        await discard().catch(() => null);
        there = false;
      }
    });
  }

  return {
    changed(state) {
      waiting = state;
      clearTimeout(timer);
      timer = setTimeout(run, delay);
    },
    saved() {
      clearTimeout(timer);
      timer = null;
      waiting = null;
      there = false;
      round += 1;
      return flight;
    },
    holds() {
      return there;
    },
  };
}

// Whether a closing page may send `body` (keepalive; an object, or the text it goes as): a browser takes at most
// 64 KiB, counted in bytes; Czech text or an emoji takes more than one (review of 7. 12.).
const KEEPALIVE_MOST = 60000;
export function fitsLeaving(body) {
  return new Blob([typeof body === "string" ? body : JSON.stringify(body)]).size <= KEEPALIVE_MOST;
}
