// The form of the trunk in the tree view, shared by the layout (treelayout.js), the wood (treewood.js) and the mascot's
// way along it: where its middle runs and how thick it is. Both are functions of x alone (px from the
// edge of the ground), so a trunk that goes on never moves what already stands. No DOM.

import { clamp, ease } from './treemath.js';

export const TRUNK = { root: 28, far: 24, long: 900 };   // half its width at the roots and far from them, and how fast it gets there

// Its middle: level at the roots, then up and down in waves so long and low that a row of steps on it reads as one line.
export function axisAt(x) {
  if (x <= 0) return 0;
  return ease(x / 150) * (1.25 * Math.sin(x / 99 + 0.5) + 0.75 * Math.sin(x / 47 + 2.0));
}

// Half its width: thicker towards the roots, with a flare where it comes out of the ground.
export function coreAt(x) {
  const w = TRUNK.far + (TRUNK.root - TRUNK.far) * Math.exp(-Math.max(0, x) / TRUNK.long);
  return w * (1 + 0.42 * clamp(1 - x / 96, 0, 1) ** 2.2);
}
