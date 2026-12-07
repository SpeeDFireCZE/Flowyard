// SPDX-License-Identifier: AGPL-3.0-or-later
// The maker's saves (plan 60; review of plan 60, I1): a change is saved `delay` ms after the last one, one save at a
// time: a change while a save is on its way waits for it and goes with the new revision (else the maker's own second
// save would come back "changed meanwhile"). A save refused as changed meanwhile (another tab, another person) stops
// the saves until the draft is read again.
export function createSaver({ send, revision, delay, data, onState, onSaved = () => {} }) {
  let current = revision;
  let dirty = false;
  let timer = null;
  let flight = null;
  let stopped = false;
  let failed = false;

  async function once() {
    dirty = false;
    failed = false;
    onState("saving");
    const found = await send(data(), current);
    if (found.status === 409) {
      stopped = true;
      onState("conflict");
    } else if (found.status !== 200) {
      failed = true;
      dirty = true;
      onState("failed");
    } else {
      current = found.body.revision;
      onSaved(found.body);
      onState(dirty ? "changed" : "saved");
    }
  }

  function run() {
    clearTimeout(timer);
    timer = null;
    if (flight || stopped || !dirty) return flight;
    flight = once().finally(() => {
      flight = null;
      if (dirty && !stopped && !failed) run();
    });
    return flight;
  }

  return {
    changed() {
      if (stopped) return;
      dirty = true;
      onState("changed");
      clearTimeout(timer);
      timer = setTimeout(run, delay);
    },
    // Everything typed saved now: whether it was (false after "changed meanwhile" or a failure).
    async flush(force = false) {
      if (force) dirty = true;
      clearTimeout(timer);
      timer = null;
      while (!stopped && (flight || (dirty && !failed))) await (flight || run());
      return !stopped && !failed && !dirty;
    },
    // What a page being left still has to send (null: nothing), for a save of its own (keepalive).
    pending() {
      return dirty && !stopped ? { data: data(), revision: current } : null;
    },
  };
}
