// SPDX-License-Identifier: AGPL-3.0-or-later
// The canvas fits the flow when it opens; when a phone turns or the window's width changes much (a quarter), it fits
// it again, unless the reader moved the canvas since (TODO of the editor; plan 53). The height alone never refits:
// a phone's keyboard takes it while one types in a step's window.
export function shouldRefit(before, now, moved) {
  if (moved || !before?.width || !now?.width) return false;
  return Math.abs(before.width - now.width) / before.width >= 0.25;
}

// Whether a move was the reader's and changed the view (review of plans 51-54, M6): the canvas says a move starts on
// every press, a tap that moves nothing included; a fit or a zoom of the editor's own carries no event.
export function readerMoved(start, end) {
  if (!start?.event || !start.viewport || !end?.viewport) return false;
  const [a, b] = [start.viewport, end.viewport];
  return a.x !== b.x || a.y !== b.y || a.zoom !== b.zoom;
}
