// The ways beside the trunk of the tree view that come back to it: a helper's branch, which parts from the trunk, goes
// along beside it and flows into it again like a side channel of a river, and the way the findings of a check take back
// to the coder. Here are their middle lines, as heights over x (px, as in treelayout.js); treewood.js makes them wood.
// No DOM.

import { STEP, clamp, resample } from './treemath.js';
import { axisAt, coreAt } from './treeform.js';

const LANE = 98, APART = 64;       // from the trunk's middle to the first lane beside it, and from one lane to the next
export const LEAVE = 30;           // from the middle of the step that splits the work to where a branch begins to leave
export const INSIDE = 90, IN = 22; // how far its strands go on inside the trunk where it leaves, and where it is back: no end of one is ever seen
                                   // (the trunk may end not far behind the step it comes back to)
export const BACK = 122;           // from the last step of a check to the step on the trunk that its findings go to, at least
const WAVE = 3.2;                  // how high the wave of a branch is (it is 550 long)

export const levelOf = (lane) => LANE + APART * lane;
// How long a branch takes to its level, and back.
export const runOf = (q) => 84 + 0.74 * Math.abs(q.level - (q.over ? q.over.level : 0));

// The soft step from 0 to 1: no corner at either end.
export function soft(t) { t = clamp(t, 0, 1); return t * t * t * (t * (t * 6 - 15) + 10); }

// The height of a branch at u: { side, level, u0: where it begins to leave, u1: where it is back (null while it is open),
// ph, over: the branch it leaves, if that is not the trunk }.
export function branchY(q, u) {
  const run = runOf(q), up = soft((u - q.u0) / run) * (q.u1 == null ? 1 : 1 - soft((u - q.u1 + run) / run));
  const from = q.over ? branchY(q.over, u) : axisAt(u) + q.side * coreAt(u) * 0.36;
  return from * (1 - up) + q.side * q.level * up + WAVE * Math.sin(u / 88 + q.ph) * clamp(up * 1.4 - 0.4, 0, 1);
}

// The height of the way back at u: { side, u0, v0: the step it comes from, u1: the step it goes to }. It comes out from
// behind the step, dips a little, and rises in one long S.
export function backY(q, u) {
  const s = soft((u - q.u0 - 12) / (q.u1 - q.u0 - 26));
  return (q.v0 + q.side * 5 * Math.sin(clamp((u - q.u0) / 40, 0, 1) * Math.PI)) * (1 - s) + (axisAt(u) + q.side * coreAt(u) * 0.30) * s;
}

// A height over x as a line from a to b, its points STEP apart.
export function lineOver(y, a, b) {
  const P = [];
  for (let u = a; u < b; u += 3) P.push([u, y(u), 0]);
  P.push([b, y(b), 0]);
  return resample(P, STEP);
}
