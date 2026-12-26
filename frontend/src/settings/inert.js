// SPDX-License-Identifier: AGPL-3.0-or-later
// What the window `element` covers - the rest of the element it is placed in - is inert while it is open: the keyboard and
// a screen reader do not go on behind it (audit of 24. 12. 2026). The bar above it stays in use: Save, Run. Gives what ends
// it.
export function coverInert(element) {
  const covered = [];
  for (let inside = element; inside && inside !== element.offsetParent; inside = inside.parentElement) {
    covered.push(...[...inside.parentElement.children].filter((beside) => beside !== inside && !beside.inert));
  }
  covered.forEach((one) => { one.inert = true; });
  return () => covered.forEach((one) => { one.inert = false; });
}
