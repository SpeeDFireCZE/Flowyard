// SPDX-License-Identifier: AGPL-3.0-or-later
// A form with a choice (data-choice) whose other fields are each for some of its values (data-shown-for) shows only those of
// the chosen one: how often a task runs (the review of the GUI, 4. 12.), how long a workflow keeps files (plan 90). The others
// are hidden and sent with the value they came with: the browser checks a hidden field too and has no place to say what is
// wrong with it, so Save did nothing (audit of 24. 12. 2026). Without JavaScript every field shows, each saying for which it is.
(() => {
  for (const form of document.querySelectorAll("[data-fields-by-choice]")) {
    const choice = form.querySelector("[data-choice]");
    if (!choice) continue;
    const show = () => {
      for (const part of form.querySelectorAll("[data-shown-for]")) {
        part.hidden = !part.dataset.shownFor.split(" ").includes(choice.value);
        if (part.hidden) for (const field of part.querySelectorAll("input")) field.value = field.defaultValue;
      }
    };
    choice.addEventListener("change", show);
    show();
  }
})();
