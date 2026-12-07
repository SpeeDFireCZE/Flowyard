// SPDX-License-Identifier: AGPL-3.0-or-later
// Settings → Log: the newest line is at the bottom of the box, so the box starts scrolled there.
(() => {
  const box = document.getElementById("log-view");
  if (box) box.scrollTop = box.scrollHeight;
})();
