// SPDX-License-Identifier: AGPL-3.0-or-later
// Whether the editor may move things (the owner, 7. 12.): as the account chose in My account (data-motion on the
// page, templates/_look.html), else as the system asks (prefers-reduced-motion). The sheets of the page follow the
// same choice; this is for movements the editor makes by script, such as a zoom to a step.
export function moves() {
  const chosen = document.documentElement?.dataset?.motion;
  if (chosen === "on") return true;
  if (chosen === "off") return false;
  return !window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
}

// The length of a movement of `ms`, or 0 when nothing should move.
export function moveFor(ms) {
  return moves() ? ms : 0;
}
