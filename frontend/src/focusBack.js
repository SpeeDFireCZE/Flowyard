// SPDX-License-Identifier: AGPL-3.0-or-later
// The focus goes back where it was when a window or a panel closes, or on when a row is removed: it fell to the top of the
// page, and the next Tab began at the way back to the workflow (audit of 24. 12. 2026).
import { nextTick, watch } from "vue";

// Whether nothing has the focus: what had it is gone.
function lost() {
  return !document.activeElement || document.activeElement === document.body;
}

// When `open` (a ref of what shows the window, false or null when it is closed) closes and the focus is lost with it, or the
// browser gave it back to what is of something else by now (isOther(what it was)): `to(what it was)` puts it somewhere.
export function focusAfter(open, to, isOther = () => false) {
  watch(open, (now, before) => {
    if (!now && before) nextTick(() => (lost() || isOther(before)) && to(before));
  });
}

// The same, first of all to what had the focus as it opened.
export function focusBack(open, otherwise, isOther = () => false) {
  let from = null;
  watch(open, (now, before) => {
    if (now && !before) from = document.activeElement;
  }, { flush: "sync" });
  focusAfter(open, (was) => {
    if (from && from !== document.body && from.isConnected && !isOther(was)) from.focus({ preventScroll: true });
    else otherwise(was);
  }, isOther);
}

// The row at `index` of `list` was removed, its button with it: the focus on the button of the row that took its place,
// else of the one before, else on Add.
export async function focusBeside(list, index) {
  await nextTick();
  const buttons = list.querySelectorAll("[data-remove-row]");
  (buttons[index] || buttons[buttons.length - 1] || list.querySelector("[data-add-row]"))?.focus();
}
