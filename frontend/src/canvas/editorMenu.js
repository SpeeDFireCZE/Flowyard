// SPDX-License-Identifier: AGPL-3.0-or-later
// The editor's menu (plan 62; the owner, 8. 12.): the right button opens it at the pointer, a long press on a touch
// screen too. What it holds depends on what was under the pointer (`packable`: a step that is in no package); one who
// only reads gets none.
// `label`: the English text, translated where the menu is drawn (EditorMenu.vue).
export function menuItems(target, readOnly) {
  if (readOnly) return [];
  if (target.kind === "note") {
    return [{ action: "edit-note", label: "Edit the note" }, { action: "remove-note", label: "Remove the note" }];
  }
  return [{ action: "add-note", label: "Add a sticky note" },
    ...(target.packable ? [{ action: "pack", label: "Pack into a package" }] : [])];
}

// A finger held still for `delay` ms (a few px of a finger's wobble allowed) calls onPress with the down event.
export function longPress(onPress, { delay = 500, slack = 8 } = {}) {
  let timer = null;
  let start = null;
  function cancel() {
    clearTimeout(timer);
    timer = null;
  }
  return {
    down(event) {
      cancel();
      start = { x: event.clientX, y: event.clientY };
      timer = setTimeout(() => {
        timer = null;
        onPress(event);
      }, delay);
    },
    move(event) {
      if (timer && Math.hypot(event.clientX - start.x, event.clientY - start.y) > slack) cancel();
    },
    up: cancel,
  };
}
