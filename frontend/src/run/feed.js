// SPDX-License-Identifier: AGPL-3.0-or-later
// The loading of the list of runs (plan 16; review of plan 16, I4, M5, M6), apart from the component
// so it is tested: every question has a ticket, and an answer to a question that is no longer the
// latest is dropped (a filter changed, a newer refresh asked); a failed load keeps the runs it had
// and says so until a load works; a refresh of the first page also reads again each live run that
// page no longer holds. `api` is {page(filters, page), one(id)}; `state` may be reactive.
// How soon a run that goes on is looked at again; one that waits for an answer may do so for days.
export const LOOK_AGAIN = { queued: 1000, running: 1000, waiting: 5000 };
const LIVE = Object.keys(LOOK_AGAIN);

export function createFeed(api, state = { items: [], page: 1, pages: 1, failed: false, loaded: false }) {
  let ticket = 0;
  let filters = {};

  async function stillLive(mine, fresh) {
    const held = new Set(fresh.map((run) => run.id));
    const others = state.items.filter((run) => !held.has(run.id) && LIVE.includes(run.status));
    if (!others.length) return true;
    const again = (run) => api.one(run.id).catch((error) => (error?.status === 404 ? null : run)); // null: it is gone
    const read = await Promise.all(others.map(again));
    if (mine !== ticket) return false;
    const now = new Map(others.map((run, index) => [run.id, read[index]]));
    state.items = state.items.map((run) => (now.has(run.id) ? now.get(run.id) : run)).filter(Boolean);
    return true;
  }

  async function load(first = false) {
    const mine = ++ticket;
    const page = first ? 1 : state.page + 1;
    let found;
    try {
      found = await api.page(filters, page);
    } catch {
      if (mine === ticket) state.failed = true;
      return;
    }
    if (mine !== ticket) return;
    if (first) {
      const fresh = new Map(found.items.map((run) => [run.id, run]));
      const lowest = found.items.at(-1)?.id ?? 0;
      const older = state.items.filter((run) => !fresh.has(run.id) && run.id < lowest);
      state.items = [...found.items, ...older];
      if (!(await stillLive(mine, found.items))) return;
    } else {
      const had = new Set(state.items.map((run) => run.id));
      state.items = [...state.items, ...found.items.filter((run) => !had.has(run.id))];
      state.page = page;  // once it is here: one that failed was left out for good
    }
    state.pages = found.pages;
    state.failed = false;
    state.loaded = true;
  }

  return {
    state,
    load,
    more: () => load(false),
    setFilters(next) {
      filters = next;
      state.items = [];
      state.page = 1;
      state.loaded = false;
      return load(true);
    },
    // How soon to look again (ms), null when nothing goes on
    pause: () => {
      const waits = state.items.filter((run) => LIVE.includes(run.status)).map((run) => 2 * LOOK_AGAIN[run.status]);
      return waits.length ? Math.min(...waits, 5000) : null;
    },
  };
}
