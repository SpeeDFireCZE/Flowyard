// SPDX-License-Identifier: AGPL-3.0-or-later
// Settings → Tasks and backups (the review of the GUI, 4. 12.): a schedule's card shows only the fields of the
// chosen "how often" (data-shown-for). The others are only hidden, still sent: the server takes what it needs. Without
// JavaScript every field shows, each saying for which it is.
(() => {
  for (const form of document.querySelectorAll("[data-task-form]")) {
    const every = form.querySelector("[data-every]");
    if (!every) continue;
    const show = () => {
      for (const part of form.querySelectorAll("[data-shown-for]")) {
        part.hidden = !part.dataset.shownFor.split(" ").includes(every.value);
      }
    };
    every.addEventListener("change", show);
    show();
  }
})();
