// SPDX-License-Identifier: AGPL-3.0-or-later
// v-scrolled: a part that scrolls takes the focus, so that the keys scroll it (not every browser gives it by itself); one that fits is
// passed over. Looked at when its place changes (a dialog shown, a window made smaller) and when what is in it does.
function mark(element) {
  if (element.scrollHeight > element.clientHeight) element.tabIndex = 0;
  else element.removeAttribute("tabindex");
}
let places = null;
export const vScrolled = {
  mounted(element) {
    places ??= new ResizeObserver((changed) => changed.forEach(({ target }) => mark(target)));
    places.observe(element);
  },
  updated: mark,
  unmounted: (element) => places.unobserve(element),
};
