// SPDX-License-Identifier: AGPL-3.0-or-later
// A list whose rows are ticked for one action (Settings → Files; plan 90): the tick in the head takes all on the page, those
// that may be chosen; it is half when some are. Without JavaScript it is not there.
(() => {
  for (const list of document.querySelectorAll("[data-tick-list]")) {
    const all = list.querySelector("[data-tick-all]");
    const rows = [...list.querySelectorAll("tbody input[type=checkbox]:not(:disabled)")];
    if (!all || !rows.length) continue;
    const show = () => {
      const count = rows.filter((row) => row.checked).length;
      all.checked = count === rows.length;
      all.indeterminate = count > 0 && count < rows.length;
    };
    all.hidden = false;
    all.addEventListener("change", () => {
      for (const row of rows) row.checked = all.checked;
    });
    list.addEventListener("change", show);
    window.addEventListener("pageshow", show);  // brought back by Back, with its ticks
    show();
  }
})();
