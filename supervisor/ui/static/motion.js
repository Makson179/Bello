// Motion for the run map. One frame loop for the whole page, which runs only while something moves, and one
// way to move: an offset from where a thing belongs that decays to zero by elapsed time, so a 60 Hz and a
// 120 Hz display show the same motion. A target that changes mid-way pushes the offset from its current value
// and speed: nothing queues and nothing snaps back. No overshoot: the curve is monotonic.

export const motion = { off: false };   // a switch for tests: true shows every state at once

const subs = new Set();
let frame = 0;

function tick(now) {
  frame = 0;
  for (const fn of Array.from(subs)) if (fn(now) === false) subs.delete(fn);
  if (subs.size && !frame) frame = requestAnimationFrame(tick);
}

// Call fn(time) on every frame from the next one on, until it returns false.
export function run(fn) {
  subs.add(fn);
  if (!frame) frame = requestAnimationFrame(tick);
}

export function stop(fn) {
  subs.delete(fn);
  if (!subs.size && frame) { cancelAnimationFrame(frame); frame = 0; }
}

export function reduced() {
  return typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

// True when nothing may animate: a hidden tab, the system's reduce-motion setting, or the tests' switch.
export function still() { return motion.off || document.hidden || reduced(); }

export class Off {
  constructor() { this.v0 = 0; this.t0 = 0; this.dur = 1; this.m = 0; }

  get on() { return this.v0 !== 0; }

  // The offset at a time: v0 at the start, zero for good once the time is up. `m` is the starting slope of the
  // curve: 0 eases in and out, 3 eases out; anything between is monotonic too.
  at(now) {
    if (this.v0 === 0) return 0;
    const p = (now - this.t0) / this.dur;
    if (p >= 1) { this.v0 = 0; return 0; }
    if (p <= 0) return this.v0;
    return this.v0 * (1 - (((p - 2) * p + 1) * p * this.m + (3 - 2 * p) * p * p));
  }

  // How fast the offset changes, per millisecond.
  speed(now) {
    if (this.v0 === 0) return 0;
    const p = Math.max(0, (now - this.t0) / this.dur);
    if (p >= 1) return 0;
    return -this.v0 * (1 - p) * (this.m + (6 - 3 * this.m) * p) / this.dur;
  }

  // Start at a given offset.
  set(now, v0, dur, m = 3) {
    this.v0 = dur > 0 ? v0 : 0; this.t0 = now; this.dur = dur; this.m = m;
    return this;
  }

  // The target moved by `delta` (the old target minus the new one): go on from the current value, at the
  // current speed when that already leads to the new target. From rest the curve starts with slope `m0`.
  push(now, delta, dur, m0 = 0) {
    const speed = this.speed(now);
    const value = this.at(now) + delta;
    if (!(dur > 0) || Math.abs(value) < 0.005) { this.v0 = 0; return this; }
    const m = speed === 0 ? m0 : -speed * dur / value;
    this.m = m <= 0 ? 0 : Math.min(3, Math.max(m0, m));
    this.v0 = value; this.t0 = now; this.dur = dur;
    return this;
  }

  snap() { this.v0 = 0; }
}
