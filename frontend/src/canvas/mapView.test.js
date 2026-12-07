// SPDX-License-Identifier: AGPL-3.0-or-later
import { describe, expect, test } from "vitest";
import { centreFor, fitBox, mapBounds, mapMargin, toFlow } from "./mapView.js";

describe("the map of the workflow (the owner, 7. 12.)", () => {
  test("its bounds hold the steps (with a margin) and the view", () => {
    const steps = [{ x: 0, y: 0, width: 200, height: 70 }, { x: 600, y: 300, width: 200, height: 70 }];
    expect(mapBounds(steps, { x: 1000, y: -100, width: 400, height: 200 }, 50))
      .toEqual({ x: -50, y: -100, width: 1450, height: 520 });
    expect(mapBounds([], { x: 10, y: 20, width: 400, height: 200 }, 50)).toEqual({ x: 10, y: 20, width: 400, height: 200 });
  });

  test("the box keeps the map's proportions, centred on the bounds", () => {
    const box = fitBox({ x: 0, y: 0, width: 1800, height: 600 }, 180, 120);
    expect(box).toEqual({ x: 0, y: -300, width: 1800, height: 1200 });
  });

  test("a point of the map is where it is on the canvas", () => {
    const box = { x: 0, y: -300, width: 1800, height: 1200 };
    expect(toFlow({ x: 90, y: 60 }, box, 180, 120)).toEqual({ x: 900, y: 300 });
    expect(toFlow({ x: 0, y: 0 }, box, 180, 120)).toEqual({ x: 0, y: -300 });
  });

  test("the view centred under the pointer even as the map grows with it (the owner, 7. 12.)", () => {
    const steps = [{ x: 0, y: 0, width: 200, height: 70 }, { x: 800, y: 300, width: 200, height: 70 }];
    const view = { x: 100, y: 0, width: 600, height: 400 };
    const margin = mapMargin(view);
    for (const point of [{ x: 90, y: 60 }, { x: 120, y: 80 }, { x: 40, y: 30 }, { x: 178, y: 60 }, { x: 2, y: 2 }]) {
      const centre = centreFor(point, steps, view, margin, 180, 120);
      const moved = { ...view, x: centre.x - view.width / 2, y: centre.y - view.height / 2 };
      const box = fitBox(mapBounds(steps, moved, margin), 180, 120);
      const back = { x: ((centre.x - box.x) / box.width) * 180, y: ((centre.y - box.y) / box.height) * 120 };
      if (point.x > 20 && point.x < 160) {  // inside the map: the view's middle under the pointer
        expect(Math.abs(back.x - point.x)).toBeLessThan(1);
        expect(Math.abs(back.y - point.y)).toBeLessThan(1);
      }
      expect(moved.x).toBeGreaterThanOrEqual(box.x - 0.5);  // and the view's box always inside the map
      expect(moved.x + moved.width).toBeLessThanOrEqual(box.x + box.width + 0.5);
    }
  });

  test("zoomed out (a view larger than the flow) the view still follows the pointer smoothly to every point", () => {
    const steps = [{ x: 0, y: 0, width: 200, height: 70 }, { x: 500, y: 100, width: 200, height: 70 }];
    const view = { x: -400, y: -300, width: 1600, height: 900 };  // the whole flow in it, and more
    const margin = mapMargin(view);
    let last = null;
    for (let x = 2; x <= 178; x += 4) {
      const centre = centreFor({ x, y: 60 }, steps, view, margin, 180, 120);
      if (last) {
        expect(centre.x).toBeGreaterThanOrEqual(last.x);  // never back
        expect(centre.x - last.x).toBeLessThan(view.width / 4);  // no jump for 4 pixels of the map
        // never stuck where the box can go (its middle stays half its width off the map's edge)
        if (x > 45 && x < 135) expect(centre.x).toBeGreaterThan(last.x);
      }
      last = centre;
    }
    const middle = centreFor({ x: 90, y: 60 }, steps, view, margin, 180, 120);
    expect(Math.abs(middle.x - 350)).toBeLessThan(40);  // the map's middle is the flow's middle
  });
});
