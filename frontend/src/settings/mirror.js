// SPDX-License-Identifier: AGPL-3.0-or-later
// The copy of a field's text that lies behind it (ExprField: {{ }} in colour; CodeField: a wavy line under what is
// wrong), while the field's own text is clear: written as the field writes its own, and scrolled with it.
const COPIED = ["fontFamily", "fontSize", "fontWeight", "lineHeight", "letterSpacing", "paddingTop", "paddingRight",
  "paddingBottom", "paddingLeft", "borderTopWidth", "borderRightWidth", "borderBottomWidth", "borderLeftWidth",
  "textIndent", "tabSize"];

export function scrollWith(field, mirror) {
  // a field with a scroll bar is narrower inside: the copy leaves the bar's width too (review of the night)
  const style = window.getComputedStyle(field);
  const bar = field.offsetWidth - field.clientWidth - parseFloat(style.borderLeftWidth || 0)
    - parseFloat(style.borderRightWidth || 0);
  mirror.style.paddingRight = `${parseFloat(style.paddingRight || 0) + Math.max(0, bar)}px`;
  mirror.scrollTop = field.scrollTop;
  mirror.scrollLeft = field.scrollLeft;
}

export function writeAs(field, mirror) {
  const style = window.getComputedStyle(field);
  for (const name of COPIED) mirror.style[name] = style[name];
  scrollWith(field, mirror);
}
