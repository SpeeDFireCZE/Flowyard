// SPDX-License-Identifier: AGPL-3.0-or-later
// The map of the workflow in the canvas's corner (FlowMap.vue; the owner, 7. 12.): what it shows, in the canvas's
// coordinates, and where a point of it lies on the canvas.

// The steps' box with `margin` around it, together with the view ({x, y, width, height} each).
export function mapBounds(steps, view, margin) {
  if (!steps.length) return { ...view };
  const left = Math.min(view.x, ...steps.map((one) => one.x - margin));
  const top = Math.min(view.y, ...steps.map((one) => one.y - margin));
  const right = Math.max(view.x + view.width, ...steps.map((one) => one.x + one.width + margin));
  const bottom = Math.max(view.y + view.height, ...steps.map((one) => one.y + one.height + margin));
  return { x: left, y: top, width: right - left, height: bottom - top };
}

// `bounds` grown to the map's proportions (width × height), centred: what the map's SVG shows.
export function fitBox(bounds, width, height) {
  const scale = Math.max(bounds.width / width, bounds.height / height) || 1;
  const boxWidth = width * scale;
  const boxHeight = height * scale;
  return { x: bounds.x - (boxWidth - bounds.width) / 2, y: bounds.y - (boxHeight - bounds.height) / 2,
    width: boxWidth, height: boxHeight };
}

// A point of the map (its pixels from its top left corner) on the canvas.
export function toFlow(point, box, width, height) {
  return { x: box.x + (point.x / width) * box.width, y: box.y + (point.y / height) * box.height };
}

// The view's middle to put under `point` of the map so that, the map grown or shrunk to hold the view there, the
// middle is under the point again (the owner, 7. 12.: the view's box under the pointer, never out of the map, the
// map's scale following the distance): the point worked out again with the map of the last guess, until it stays.
export function centreFor(point, steps, view, margin, width, height) {
  // The view's middle goes at most a margin past the flow (the map keeps a scale near its own, no leap at its edge).
  const reach = steps.length ? mapBounds(steps, { x: steps[0].x, y: steps[0].y, width: 0, height: 0 }, margin) : null;
  const within = (at) => (reach ? { x: Math.min(Math.max(at.x, reach.x), reach.x + reach.width),
    y: Math.min(Math.max(at.y, reach.y), reach.y + reach.height) } : at);
  let centre = within(toFlow(point, fitBox(mapBounds(steps, view, margin), width, height), width, height));
  for (let round = 0; round < 600; round += 1) {
    const moved = { ...view, x: centre.x - view.width / 2, y: centre.y - view.height / 2 };
    const next = within(toFlow(point, fitBox(mapBounds(steps, moved, margin), width, height), width, height));
    if (Math.abs(next.x - centre.x) < 0.02 && Math.abs(next.y - centre.y) < 0.02) return next;
    centre = next;
  }
  return centre;
}

// The room around the flow on the map: as much as the view is large (the owner, 7. 12.: zoomed out, the view held the
// whole flow, the map was the view and its box could not move; with room of its size around the flow, the box goes
// smoothly over it, and the map grows only past that room).
export function mapMargin(view, least = 80) {
  return Math.max(least, Math.max(view.width, view.height) * 0.75);
}
