// SPDX-License-Identifier: AGPL-3.0-or-later
// Whether the focus leaving a menu closes it (the Save menu, plan 17; review of plan 17, I-1): only
// when it moves to an element outside the menu. A focus that goes nowhere leaves it open: Safari and
// Firefox on macOS do not focus a clicked button, they only blur the one that had the focus, so a
// click on an item would close the menu before it lands. One that goes to what holds the menu leaves it open too: in a
// step's window Safari gives the focus to the window then, the nearest around the button that takes it (review of plan 99).
// A click outside closes it by itself (pointerdown, BarMenu.vue).
export function leavesMenu(menu, next) {
  return Boolean(next) && !menu?.contains(next) && !next.contains?.(menu);
}

// Enter held down presses a button again and again: only the first time counts.
export function pressedOnce(event) {
  if (event.repeat) event.preventDefault();
}

// The item the key moves to in a menu of `count` items from `index` (-1: none yet): the arrows go
// round at the ends, Home and End to the first and the last; null for any other key.
export function nextItem(index, count, key) {
  if (!count) return null;
  if (key === "ArrowDown") return (index + 1) % count;
  if (key === "ArrowUp") return (index - 1 + count) % count;
  if (key === "Home") return 0;
  if (key === "End") return count - 1;
  return null;
}
