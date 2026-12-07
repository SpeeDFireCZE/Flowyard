// SPDX-License-Identifier: AGPL-3.0-or-later
// Whether the reader uses a finger (a touch screen as the main pointer). There a field that takes the
// focus by itself brings the keyboard up and, with text under 16 px, makes the browser zoom the page
// in - which the canvas then keeps, as it takes the pinch for itself (the owner on a phone, 28. 11.).
export function touchFirst() {
  return Boolean(window.matchMedia?.("(pointer: coarse)").matches);
}
