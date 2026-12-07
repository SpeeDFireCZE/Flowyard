// SPDX-License-Identifier: AGPL-3.0-or-later
// Where the bar over a clicked step goes so it stays inside the canvas (the walk-through of plan 20 found
// it cut at the right edge on a phone): a shift along x, and below the step when there is no room above.
// `bar` and `canvas` are rectangles ({top, left, right}) as getBoundingClientRect gives them.
export function placeBar(bar, canvas, margin = 4) {
  let shift = 0;
  if (bar.right > canvas.right - margin) shift = canvas.right - margin - bar.right;
  if (bar.left + shift < canvas.left + margin) shift = canvas.left + margin - bar.left;
  return { shift: Math.round(shift), below: bar.top < canvas.top + margin };
}
