// SPDX-License-Identifier: AGPL-3.0-or-later
// The side Alt+arrows go to in a step's window (the owner, 7. 12.): "before", "after", or null. Never from a field one
// types into: there Option+arrow moves the cursor by a word on a Mac (review of 7. 12.).
const TYPED = new Set(["TEXTAREA", "SELECT"]);
const NOT_TYPED = new Set(["checkbox", "radio", "button", "submit", "reset", "range", "color", "file"]);

function typedInto(target) {
  if (!target) return false;
  if (target.isContentEditable || TYPED.has(target.tagName)) return true;
  return target.tagName === "INPUT" && !NOT_TYPED.has(target.type);
}

export function stepKey(event) {
  if (!event.altKey || event.ctrlKey || event.metaKey || typedInto(event.target)) return null;
  return { ArrowLeft: "before", ArrowRight: "after" }[event.key] || null;
}
