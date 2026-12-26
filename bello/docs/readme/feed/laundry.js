// The Smart Execution of feed-05-features: three washing machines, on the left one after another, with a grey one who waits and asks, on the
// right all at once. The board ExecB4, taken apart for tools/drawn_svg.py (data-part). It opens in the middle of the race.
//   laundry(root, how) -> draw(second), a loop of 8 seconds
// how: unit (the size of a pixel), sides (where the two rows of machines stand), names (how far the words under them are down), dots (screen
// pixels in a unit).
window.laundry = (root, { unit: U, sides, names, dots }) => {
  const clamp = v => Math.min(1, Math.max(0, v)), ease = v => (v = clamp(v)) * v * (3 - 2 * v), mix = (a, b, p) => a + (b - a) * p;
  // The race. The jobs take build 60 s, tests 40 s, types 20 s: one after another 2:00, all at once 1:00. The loop has 8 s and 20 seconds of work go by
  // in each of them. It opens in the middle of the race, one side ends at 1:00 and rests, the other goes on to 2:00, everything empties, both start again.
  const LOOP = 8, OPENS = 17, OVER = (120 - OPENS) / 20, AGAIN = LOOP - OPENS / 20, NEED = [60, 40, 20], WAITS = [0, 60, 100], WORK = ["build", "tests", "types"];
  const seconds = t => t < OVER ? OPENS + 20 * t : t < AGAIN ? 120 : 20 * (t - AGAIN), emptied = t => t < AGAIN - .65 || t >= AGAIN ? 0 : ease((t - AGAIN + .65) / .45);
  const uneven = p => p <= 0 ? 0 : p >= 1 ? 1 : p + .03 * Math.sin(4 * Math.PI * p);              // work never runs like a ruler
  const queued = (i, s) => uneven(clamp((s - WAITS[i]) / NEED[i])), together = (i, s) => uneven(clamp(s / NEED[i]));

  // ---- flat pixels: every canvas is a few units wide, every block in its own clear colour, nothing between the blocks
  const sheet = (k, x, y, w, h, part) => {
    const c = document.createElement("canvas"); c.width = w * dots; c.height = h * dots; if (part) c.dataset.part = part;
    c.style.cssText = `left:${sides[k][0] + x * U}px;top:${sides[k][1] + y * U}px;width:${w * U}px;height:${h * U}px`; root.append(c);
    const page = c.getContext("2d"), box = (a, b, m, n, hue) => { page.fillStyle = hue; page.fillRect((a - x) * dots, (b - y) * dots, m * dots, n * dots); };
    return { c, box, wipe: () => page.clearRect(0, 0, c.width, c.height), sprite: (rows, hues, a, b) => rows.forEach((row, j) => [...row].forEach((s, i) => hues[s] && box(a + i, b + j, 1, 1, hues[s]))) };
  };
  const place = (e, x, y) => { e.style.transform = `translate(${(x * U).toFixed(3)}px, ${(y * U).toFixed(3)}px)`; };
  // the creature at its lowest resolution, nine by seven, and his question
  function man({ box }, { eyes = "open", arms = "down", step = 0, legs = 1, hues = ["#86e7ef", "#45bccd", "#08202a"] } = {}, x = 0, y = 0) {
    const [b, l, d] = hues, a = [[0, 0], [0, -1], [0, 0], [-1, 0]][step]; box(x + 2, y + 6 + a[0], 1, legs, l); box(x + 6, y + 6 + a[1], 1, legs, l);
    box(x + 2, y, 2, 1, b); box(x + 5, y, 2, 1, b); box(x + 1, y + 1, 7, 5, b); for (const e of [2, 5]) eyes === "open" ? box(x + e, y + 2, 2, 2, d) : box(x + e, y + 3, 2, 1, d);
    for (const [i, j] of arms === "right" ? [[0, 4], [8, 3], [9, 2]] : [[0, 4], [8, 4]]) box(x + i, y + j, 1, 1, l);
  }
  const GREYMAN = ["#6d7a8d", "#4f5a69", "#f2f5f9"], WHITE = "#dfe4ea";
  const round = (cx, cy, r, f) => { for (let y = Math.floor(cy - r); y <= cy + r; y++) for (let x = Math.floor(cx - r); x <= cx + r; x++) { const d = Math.hypot(x - cx, y - cy); if (d <= r) f(x, y, d); } };

  // ---- a washing machine: the ring of its door closes like a clock, behind the glass the laundry tumbles
  //             body       top        low        ring on    ring off   glass      water      done       tick       laundry
  const LOOK = [["#2a323d", "#3d4754", "#1f262f", "#c3c9d2", "#434d5a", "#12171e", "#333c48", "#8d95a1", "#12161d", ["#8b94a1", "#59626f", "#707986"]],
                ["#1d4a57", "#33788a", "#143641", "#e9fdff", "#2f6f80", "#0b1f27", "#15596a", "#86e7ef", "#06222b", ["#7fd9e3", "#3f97a5", "#5cbac7"]]], IDLE = ["#1a2028", "#252d37", "#141920"];
  const machines = [0, 1].flatMap(k => [0, 1, 2].map(i => {
    const [b, top, low, on, off, , water, done, mark, cloth] = LOOK[k], x = 18 * i, cx = x + 8, cy = 13;
    const body = ({ box }, B, lamps, ring, inside) => {
      box(x, 0, 17, 22, B[0]); box(x, 0, 17, 1, B[1]); box(x, 4, 17, 1, B[2]); box(x, 21, 17, 1, B[2]); box(x + 1, 2, 4, 1, lamps || B[1]); box(x + 13, 2, 1, 1, B[1]); box(x + 15, 2, 1, 1, lamps || B[1]);
      round(cx, cy, 7.4, (a, c, d) => box(a, c, 1, 1, d > 5.6 ? ring : inside));
    };
    const idle = sheet(k, x, 0, 17, 22, "pic"); body(idle, IDLE, null, IDLE[1], "#0c0f14"); idle.box(cx - 3, cy - 3, 2, 1, "#1d242d");
    const runs = sheet(k, x, 0, 17, 22, "pic"); body(runs, [b, top, low], on, off, water);
    const door = sheet(k, cx - 5, cy - 5, 11, 11, "pic"); let shown;
    const ring = [[0, -7], [0, 0], [-7, 0], [-7, -7]].map(([a, c]) => ({ ...sheet(k, cx + a, cy + c, 8, 8, "pic"), x: cx + a, y: cy + c, pixels: [], lit: 0 }));     // in quarters; where two meet, both have the pixels
    round(cx, cy, 7.4, (a, c, d) => { const turn = (Math.atan2(a - cx, cy - c) / (2 * Math.PI) + 1) % 1; if (d > 5.6) for (const q of ring) if (a >= q.x && a < q.x + 8 && c >= q.y && c < q.y + 8) q.pixels.push([a, c, turn]); });
    return (p, t) => {
      runs.c.style.opacity = door.c.style.opacity = p > 0 ? 1 : 0;
      for (const q of ring) { const lit = q.pixels.filter(([, , turn]) => p > 0 && turn <= p); q.c.style.opacity = lit.length ? 1 : 0; if (lit.length !== q.lit) { q.lit = lit.length; q.wipe(); for (const [a, c] of lit) q.box(a, c, 1, 1, on); } }
      // what is in the door: laundry on its way round, or done
      const now = p <= 0 ? "" : p >= 1 ? "done" : t; if (now === shown) return; shown = now; door.wipe();
      if (p >= 1) { round(cx, cy, 5.6, (a, c) => door.box(a, c, 1, 1, done)); door.sprite(["....x", "...xx", "x.xx.", "xxx..", ".x..."], { x: mark }, cx - 2, cy - 2); }
      else if (p > 0) round(cx, cy, 5.5, (a, c, d) => { const w = ((Math.atan2(c - cy, a - cx) + d * .34 - t * 1.5 * Math.PI + .1) / (2 * Math.PI) * 6 % 6 + 6) % 6 | 0; if (d > 1.1 && d < 4.75 && w % 2) door.box(a, c, 1, 1, cloth[w >> 1]); });
    };
  }));
  const tags = [0, 1].map(k => WORK.map((word, i) => { root.insertAdjacentHTML("beforeend", `<div class="tag" data-part="pic" style="left:${sides[k][0] + (18 * i + 8.5) * U}px;top:${sides[k][1] + names}px">${word}</div>`); return root.lastElementChild; }));
  const grey = sheet(0, 4, -7, 10, 7, "pic"), asks = sheet(0, 14, -9, 8, 7, "pic"), ours = sheet(1, 22, -6, 10, 8, "pic"); let pose;
  man(ours, { eyes: "shut", legs: 2 }, 22, -6);
  asks.box(16, -9, 5, 7, WHITE); asks.box(15, -8, 7, 5, WHITE); asks.box(15, -3, 1, 1, WHITE); asks.box(14, -3, 1, 1, WHITE); asks.sprite(["xx.", "..x", ".x.", "...", ".x."], { x: "#12161d" }, 17, -8);

  return t => {
    const s = seconds(t), back = emptied(t), gone = back > .5, beat = t * 1.25 % 1;
    for (const k of [0, 1]) for (const i of [0, 1, 2]) { const p = gone ? 0 : (k ? together : queued)(i, s); machines[k * 3 + i](p, t); tags[k][i].style.color = p > 0 ? (k ? "#ffffff" : "#c3c9d2") : "#7a8492"; }
    // left: he runs along to the machine that works and asks. right: nothing to ask, he sits on the middle one
    const a = ease((s - 60) / 8), b = ease((s - 100) / 7), walks = (a > 0 && a < 1) || (b > 0 && b < 1) || (back > 0 && back < 1), mx = Math.round(18 * mix(a + b, 0, back));
    const arms = beat < .55 && s < 120 && !walks ? "right" : "down", step = walks ? Math.floor(t * 12) % 4 : 0;
    if (pose !== arms + step) { pose = arms + step; grey.wipe(); man(grey, { arms, step, hues: GREYMAN }, 4, -7); }
    place(grey.c, mx, 0); place(asks.c, mx, beat < .1 ? 1 : 0); asks.c.style.opacity = s < 120 && beat < .82 && !walks ? 1 : 0;
    document.querySelector(".aura").style.opacity = 1 - back * .8;
  };
};
