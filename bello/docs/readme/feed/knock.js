// The Smart Execution of feed-05-features: two places, one clock. On the left a grey creature knocks on its computer and pays with every knock, on
// the right the mascot says one sentence and sleeps. The board ExecG1, taken apart for tools/drawn_svg.py (data-part): the words are pictures, the
// lights, the computers and the two creatures are one drawing on each side.
//   knock([left, right], how) -> draw(second), a loop of 16 seconds
// left and right: the elements the two places are laid out in, in the numbers of the board, which is 838 px wide (the floor is at 392).
// how: sharp (points of the finished picture in a px of the board), edges (from where to where each place is seen; its light ends there).
window.knock = (places, { sharp, edges = [[0, 838], [0, 838]] }) => {
  const clamp = v => Math.min(1, Math.max(0, v)), ease = v => (v = clamp(v)) * v * (3 - 2 * v), mix = (a, b, p) => a + (b - a) * p, between = (t, a, b) => clamp((t - a) / (b - a));
  const LOOP = 16, OPENS = 2, TAU = 2 * Math.PI, F = 392, XL = 128, XR = 710, U = 9.6, ML = Math.round(XL + 11.4 * U + 80), MR = Math.round(XR - 11.4 * U - 80);
  const n = v => +v.toFixed(2) || 0, tone = (a, b, u) => a.map((v, i) => v + (b[i] - v) * u), ink = (c, a = 1) => `rgba(${c.slice(0, 3).map(Math.round).join()},${n((c[3] ?? 1) * a)})`;
  // two lights on the canvas of the board add up. Here one lies over the other: over a ground that stands still, this colour gives the same.
  const over = (c, ground) => c.map((v, i) => v + ground[i] * (1 - v / 255));

  // ---- the clock both share: T0 .. LOOP is 0:00 .. 42:26. The loop opens at the end, when the grey one is worn out, holds it, and starts again.
  const T0 = 3.6, S = LOOP - T0, HALF = T0 + S / 2, KNOCK = [.55, 2.2, 3.75, 5, 5.95, 6.9, 7.75, 8.5, 9.15, 9.7, 10.2, 10.65, 11.05, 11.4, 11.73, 12.04, 12.35].map(v => T0 + v), NK = KNOCK.length;
  const DONE = [1, 4, NK - 1], ASK = k => k < 2 ? "Types" : k < 5 ? "Tests" : "Build", JOBS = ["types", "tests", "build"], ENDS = [.24, .32, .5], LIT = T0 + 1.25, ROWS = JOBS.map((_, k) => F - 112 + 29 * k);
  const reply = k => Math.min(.5, .42 * ((KNOCK[k + 1] ?? KNOCK[k] + 1.4) - KNOCK[k])), PRICE = k => 3.81 + (5.45 - 3.81) * k / (NK - 1);
  const back = u => { u = clamp(u); return 1 - Math.exp(-5.2 * u) * Math.cos(7.2 * u) * (1 - u); };

  // ---- the creature: 13 x 10 pixels, lit from the upper left, posed by hand. All numbers in its own pixels, from the floor between its feet, looking to the right.
  // pose: c middle of the body, r lean, q squash, h hands [back, front], e bend of the arms, f feet, k look, lid 1 open .. 0 shut, brow 1 cross .. -1 worn out, joy, fist, bh hand behind the head
  const MASK = ["...xxx.xxx...", ".xxxxx.xxxxx.", ".xxxxxxxxxxx.", "xxxxxxxxxxxxx", "xxxxxxxxxxxxx", "xxxxxxxxxxxxx", "xxxxxxxxxxxxx", "xxxxxxxxxxxxx", "xxxxxxxxxxxxx", ".xxxxxxxxxxx."], isPx = (x, y) => MASK[y]?.[x] === "x";
  const CYAN = { skin: [[43, 109, 153], [63, 159, 198], [111, 211, 230], [164, 238, 245], [217, 251, 253], [246, 255, 255]], legs: ["#58bfd8", "#3d9fc4"], arm: "#8fdcec", hand: "#d9fbfd", palm: "#6fc6da", ink: "#082029", dark: "rgba(6,18,25,.9)", rim: [226, 250, 250] };
  const GREY = { skin: [[44, 48, 58], [74, 80, 93], [116, 123, 138], [154, 161, 175], [194, 199, 210], [226, 229, 236]], legs: ["#6c7383", "#535a69"], arm: "#8d94a4", hand: "#c6cad4", palm: "#7b8292", ink: "#11141a", dark: "rgba(8,10,14,.9)", rim: [206, 216, 250] };
  const P0 = { c: [0, -8.7], r: .02, q: 0, h: [[-8.7, -5.4], [8.7, -5.4]], e: [[-.8, .7], [.8, .7]], f: [[-2.6, 0], [2.6, 0]], k: [.8, 0], lid: 1, brow: 0, joy: 0, fist: [0, 0], bh: [0, 0] }, pose = o => ({ ...P0, ...o });
  const POSE = {
    stand: P0,
    ready: pose({ c: [.2, -8.6], r: .05, h: [[-8.5, -5.6], [8.4, -9.6]], e: [[-.8, .7], [1.4, 1.6]], f: [[-3.2, 0], [2.8, 0]], k: [1, 0], brow: 1, fist: [0, 1] }),
    wind: pose({ c: [-1.7, -8.5], r: -.2, q: -.05, h: [[-9.4, -8.6], [3.2, -17.2]], e: [[-.6, 1], [4.6, 1.2]], f: [[-3.4, 0], [2.8, 0]], k: [1, -.4], brow: 1, fist: [0, 1] }),
    hit: pose({ c: [1.7, -8.1], r: .2, q: .07, h: [[-8.9, -8.8], [10.1, -10.4]], e: [[-1, -.6], [.2, -1.5]], f: [[-3.4, 0], [2.8, 0]], k: [1, .2], lid: .58, brow: 1, fist: [0, 1] }),
    tired: pose({ c: [1.4, -7.5], r: .24, q: .1, h: [[-5.6, -2.6], [8.3, -3.2]], e: [[-1.6, .2], [1.2, .2]], f: [[-3.4, 0], [3, 0]], k: [.4, 1], lid: .4 }),
    spent: pose({ c: [4, -7.5], r: .33, q: .09, h: [[-1.4, -2.2], [8.6, -2]], e: [[-1.6, 0], [1, 0]], f: [[-3, 0], [3.2, 0]], k: [.2, 1], lid: 0, brow: -1 }),
    speak: pose({ c: [.3, -8.8], r: .06, q: -.03, h: [[-8.6, -5.2], [9.4, -12.2]], e: [[-.8, .7], [1.2, 1.6]], k: [1, -.1] }),
    glad: pose({ c: [.2, -8.8], r: -.04, q: -.02, h: [[-8.8, -6.2], [9.2, -11]], e: [[-.8, .7], [1.2, 1.6]], k: [.6, 0], joy: 1 }),
    drop: pose({ c: [2.6, -6.4], q: .1, h: [[-6.4, -8.4], [10.2, -7.6]], e: [[-1.4, -.6], [.6, -.6]], f: [[-5.4, -.9], [-1.6, -.9]], k: [-.4, .2] }),
    sit: pose({ c: [3.2, -5.4], r: .08, q: .07, h: [[-5.8, -2.2], [10, -3.4]], e: [[-1, 0], [.4, 0]], f: [[-8.4, -1], [-5.4, -1]], k: [-.3, .4], lid: .8 }),
    lean: pose({ c: [4.1, -6.3], r: .36, q: .02, h: [[-1.5, -11.6], [6.2, -7.4]], e: [[-4.6, -1.2], [0, 0]], f: [[-7.4, -1], [-4.2, -1]], k: [-.5, -.2], lid: .75, bh: [1, 1] }),
    nap: pose({ c: [4, -6.1], r: .4, q: .05, h: [[-1.6, -11.4], [6, -7.2]], e: [[-4.6, -1.2], [0, 0]], f: [[-7.6, -1], [-4.4, -1]], k: [0, .3], lid: 0, bh: [1, 1] }),
    wake: pose({ c: [3.4, -6.3], r: .22, q: -.06, h: [[-6, -14.4], [9.4, -15.4]], e: [[-1.6, 1.4], [1, 1.4]], f: [[-7, -1], [-3.8, -1]], k: [.9, -.6] }),
    joyful: pose({ c: [3.4, -6.2], r: .2, q: -.02, h: [[-6.4, -13.4], [9.2, -14.4]], e: [[-1.6, 1.4], [1, 1.4]], f: [[-7, -1], [-3.8, -1]], k: [.4, -.2], joy: 1 }),
  };
  const blend = (a, b, p) => typeof a === "number" ? a + (b - a) * p : Array.isArray(a) ? a.map((v, i) => blend(v, b[i], p)) : Object.fromEntries(Object.keys(a).map(k => [k, blend(a[k], b[k], p)]));
  const mirror = p => { const m = ([x, y]) => [-x, y], s = l => [m(l[1]), m(l[0])]; return { ...p, c: m(p.c), r: -p.r, h: s(p.h), e: s(p.e), f: s(p.f), k: m(p.k), bh: [p.bh[1], p.bh[0]], fist: [p.fist[1], p.fist[0]] }; };
  // how it walks: X is how far it still has to go (negative), so its feet do not slide
  const walking = X => {
    const st = 7.2, G = X / st, D2 = .56, a = foot(0), b = foot(.5), s = Math.sin(G * TAU), up = Math.abs(s);
    function foot(w) { const p = G + w - Math.floor(G + w), m = Math.floor(G + w), here = k => (k - w) * st + st * D2 * .5; if (p < D2) return [here(m) - X, 0]; const e = (p - D2) / (1 - D2); return [mix(here(m), here(m + 1), ease(e)) - X, -1.7 * Math.sin(Math.PI * e)]; }
    return pose({ c: [.3, -8.5 - .5 * up], r: .08 + .03 * s, q: .04 - .06 * up, h: [[-8.4 + 1.8 * s, -5.6 - .5 * up], [8.6 + 1.8 * s, -5.6 - .5 * up]], f: [[a[0] - 1.4, a[1]], [b[0] + 1.4, b[1]]], k: [1, 0] });
  };
  const arrives = (t, then) => { const p = clamp(t - T0 + 1), X = -19 * (1 - p) * (1 - p * .25); return { ...blend(walking(X), then, ease((p - .82) / .18)), go: X }; };

  function grey(t) { // t runs on after the last knock
    if (t < T0) return arrives(t, POSE.ready);
    const k = KNOCK.findLastIndex(at => t >= at), w = ease((t - T0 - 3.4) / 6.6), rest = blend(POSE.ready, POSE.tired, .92 * w), since = k < 0 ? 9 : t - KNOCK[k], next = KNOCK[k + 1] ?? 1e9, until = next - t, gap = k < 0 ? 1.2 : next - KNOCK[k];
    const hit = blend(POSE.hit, { ...POSE.hit, c: [2.2, -7.5], r: .27, q: .12, lid: .72 }, w), wind = blend(POSE.wind, { ...POSE.wind, c: [-.6, -7.9], r: -.06, lid: .8, h: [[-8.6, -6.6], [4.6, -16]] }, w);
    let p = blend(hit, rest, since < .06 ? 0 : back((since - .06) / mix(.55, .4, w)));
    // while it waits it taps its foot and stares at the screen
    const idle = ease((since - .75) / .2) * ease((until - .5) / .15) * (1 - w); p.f[1][1] -= idle * .9 * Math.max(0, Math.sin(t * 17)); p.c[1] += .1 * Math.sin(t * (3 + 5 * w));
    if (k >= 0) p.c[1] += .5 * Math.exp(-(((since - reply(k) - .1) / .1) ** 2)) * (gap > .8 ? 1 : 0);
    const v = ease(1 - (until - .1) / Math.min(.42, gap * .5));
    if (until < .1) { const q = clamp(1 - until / .085) ** 2; p = blend(wind, hit, q); p.h[1][0] += 3.2 * Math.sin(Math.PI * q); p.h[1][1] -= 1.2 * Math.sin(Math.PI * q); } else if (v > 0) p = blend(p, wind, v);
    if (k === NK - 1) { p = blend(p, POSE.tired, ease((since - .75) / .35)); p = blend(p, POSE.spent, clamp((since - 1.05) / .22) ** 2); const s = since - 1.27; if (s > 0) p.q += .09 * Math.exp(-s * 7) * Math.cos(s * 22) + .025 * Math.sin(s * 7); }
    if (Math.abs(t % 3.1 - .9) < .06) p.lid = Math.min(p.lid, .05);
    return p;
  }
  const ROLE = [[T0 + .02, "speak", .28], [T0 + 1.12, "glad", .25], [T0 + 2.15, "stand", .25], [T0 + 2.35, "drop", .3], [T0 + 2.62, "sit", .14], [T0 + 3.05, "lean", .55], [T0 + 3.65, "nap", .7], [HALF + .12, "wake", .4], [HALF + .75, "joyful", .2], [HALF + 1.7, "lean", .6], [HALF + 2.4, "nap", .8]];
  function bello(t) {
    if (t < T0) return arrives(t, POSE.stand);
    let p = blend(POSE.stand, POSE.stand, 0), doze = 0; for (const [at, name, d] of ROLE) { const u = (t - at) / d; if (u <= 0) break; p = blend(p, POSE[name], name === "drop" ? clamp(u) ** 1.6 : name === "sit" ? clamp(u) : name === "wake" ? back(u * .8) : ease(u)); doze = mix(doze, name === "nap" ? 1 : 0, ease(u)); }
    const land = t - T0 - 2.76; if (land > 0 && land < .8) { const s = Math.exp(-land * 7) * Math.cos(land * 20); p.q += .13 * s; p.h[0][1] += 1.2 * s; }
    if (t < T0 + 2.1) { const b = Math.abs(Math.sin((t - T0) * 9.5)) * ease((t - T0 - .1) / .2) * (t < T0 + .95 || t > T0 + 1.15 && t < T0 + 1.95 ? 1 : 0); p.c[1] -= .35 * b; p.q -= .03 * b; p.h[1][1] -= .7 * b; }
    const cheer = ease((t - HALF - .35) / .3) * ease((HALF + 1.85 - t) / .3);
    if (cheer > 0) { const s = Math.sin((t - HALF) * 11), b = Math.abs(Math.sin((t - HALF) * 5.5)); p.c[1] -= .55 * b * cheer; p.q += (.05 - .1 * b) * cheer; p.r += .03 * s * cheer; for (const h of p.h) { h[0] += .9 * s * cheer; h[1] -= .9 * b * cheer; } p.f[0][1] -= .5 * Math.max(0, s) * cheer; p.f[1][1] -= .5 * Math.max(0, -s) * cheer; }
    const breath = Math.sin(TAU * t * 5 / LOOP); p.q += doze * .028 * breath; p.c[1] -= doze * .14 * breath; p.r += doze * .012 * breath; p.f[0][0] -= doze * .15 * breath; p.doze = doze;
    if (doze < .1 && p.joy < .5 && Math.abs(t - T0 - 2) < .06) p.lid = .05;
    return p;
  }

  // ---- the lights: a glow falls off with the distance from its source, and its colour follows its strength (white, peach, orange, plum, night)
  const DAWN = [[0, [40, 34, 96, 0]], [.05, [64, 46, 120, .1]], [.16, [128, 60, 118, .24]], [.34, [214, 96, 70, .42]], [.6, [255, 158, 88, .66]], [1, [255, 226, 192, .92]]];
  const MOON = [[0, [40, 44, 90, 0]], [.05, [58, 62, 122, .1]], [.16, [92, 98, 168, .22]], [.34, [140, 150, 212, .38]], [.6, [186, 196, 240, .6]], [1, [236, 240, 255, .9]]];
  const along = (stops, u) => { let i = 1; while (i < stops.length - 1 && u > stops[i][0]) i++; const [p, a] = stops[i - 1], [q, b] = stops[i]; return tone(a, b, clamp((u - p) / (q - p))); };
  const picture = (w, h, k, paint) => { const c = document.createElement("canvas"); c.width = Math.round(w * k); c.height = Math.round(h * k); const a = c.getContext("2d"); a.scale(k, k); paint(a, c); return c.toDataURL(); };
  const image = (href, x, y, w, h, more = "") => `<image href="${href}" x="${x}" y="${y}" width="${w}" height="${h}" preserveAspectRatio="none" ${more}/>`;
  function shine(x0, y0, x1, y1, src, ramp, { near, wide, haze, step = 2, gone = 0, seen, ground = [0, 0, 0] }) { // gone: the light ends in a soft oval, so far out
    const w = Math.round((x1 - x0) / step), h = Math.round((y1 - y0) / step), n2 = near * near, w2 = wide * wide;
    return image(picture(w, h, 1, a => {
      const im = a.createImageData(w, h);
      for (let j = 0; j < h; j++) for (let i = 0; i < w; i++) {
        const x = x0 + (i + .5) * step, y = y0 + (j + .5) * step; let e = 0; for (const [sx, sy, s] of src) { const r = (x - sx) ** 2 + (y - sy) ** 2; e += s * ((n2 / (n2 + r)) ** 1.5 + haze * (w2 / (w2 + r)) ** 2); }
        const c = along(ramp, 1 - Math.exp(-e)), far = Math.hypot((i + .5) / w * 2 - 1, (j + .5) / h * 2 - 1), soft = gone ? .5 + .5 * Math.cos(Math.PI * clamp((far - gone) / (1 - gone))) : 1;
        const side = seen ? ease((x - seen[0]) / 34) * ease((seen[1] - x) / 34) : 1; im.data.set([...over(c.slice(0, 3), ground), 255 * c[3] * soft * side], (j * w + i) * 4);
      }
      a.putImageData(im, 0, 0);
    }), x0, y0, x1 - x0, y1 - y0, 'data-soft=""');
  }
  const seen = k => edges[k][0] || edges[k][1] < 838 ? edges[k] : undefined;
  const pool = (x0, x1, m, ramp, s, k) => { const src = []; for (let x = x0; x <= x1; x += 6) src.push([x, F, s * (.12 + .88 * Math.exp(-(((x - m) / 90) ** 2)))]); return shine(Math.max(0, x0 - 60), F - 70, Math.min(838, x1 + 60), F + 64, src, ramp, { near: 3, wide: 30, haze: .1, seen: seen(k) }); };
  const HALO = [shine(ML - 200, F - 218, ML + 200, F + 52, [[ML, F - 83, .8]], MOON, { near: 40, wide: 100, haze: .22, step: 4, gone: .51, seen: seen(0) }), shine(MR - 220, F - 232, MR + 220, F + 66, [[MR, F - 83, 1.1]], DAWN, { near: 46, wide: 118, haze: .26, step: 4, gone: .51, seen: seen(1) })];
  const POOL = [pool(48, 404, ML, MOON, .16, 0), pool(434, 790, MR, DAWN, .34, 1)], SUN = shine(-150, -150, 150, 150, [[0, 0, 1.5]], DAWN, { near: 7, wide: 44, haze: .14, step: 5, ground: [95, 68, 60] });

  // ---- one place as a drawing. A part that moves has a name (data-k), and set() gives it its numbers
  const ramp = (id, [x1, y1, x2, y2], stops) => `<linearGradient id="${id}" gradientUnits="userSpaceOnUse" x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}">${stops.map(([at, c, a = 1]) => `<stop offset="${at}" stop-color="${typeof c === "string" ? c : ink(c.slice(0, 3))}" stop-opacity="${a}"/>`).join("")}</linearGradient>`;
  const bar = (x, y, w, h, r, fill, more = "") => `<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="${r}" fill="${fill}" ${more}/>`;
  // the computer: smooth, dark, nobody's product, on a round foot; s: on which side the creature stands. Case 160 x 126, 20 above the floor
  const GLASS = [8, 11, 16], computer = (m, s, rgb, core, k) => {
    const id = v => `knock-${v}${m}`;
    return `<defs>${ramp(id("foot"), [-46, 0, 46, 0], [[0, "#1a1f29"], [s < 0 ? .3 : .7, "#5b6376"], [1, "#1a1f29"]])}${ramp(id("neck"), [0, -24, 0, -4], [[0, "#0d1016"], [1, "#39404e"]])}${ramp(id("deep"), [0, -146, 0, -20], [[0, "#8790a6"], [.5, "#565e71"], [1, "#2a303c"]])
      }${ramp(id("case"), [-40, -146, 40, -20], [[0, "#3a4252"], [.5, "#242a36"], [1, "#181d26"]])}${ramp(id("rim"), [0, -146, 0, -20], [[0, [235, 240, 255], .75], [.18, [210, 218, 245], .25], [1, [200, 210, 240], .08]])}${ramp(id("lit"), [0, -146, 0, -112], [[0, "#fff", .12], [1, "#fff", 0]])
      }<radialGradient id="${id("glass")}" gradientUnits="userSpaceOnUse" cx="0" cy="-77" r="96" fx="0" fy="-72.83">${[[4 / 96, core, .5 * k], [40.8 / 96, rgb, .34 * k], [1, rgb, .06]].map(([at, c, a]) => `<stop offset="${at.toFixed(4)}" stop-color="${ink(over(c, GLASS))}" stop-opacity="${n(a)}"/>`).join("")}</radialGradient></defs>
      ${bar(-44, -7, 88, 7, 3.5, `url(#${id("foot")})`)}<path d="M-13 -24H13L17 -6H-17z" fill="url(#${id("neck")})"/>${bar(-80 + 7 * s, -143, 160, 120, 15, `url(#${id("deep")})`)}${bar(-80, -146, 160, 126, 16, `url(#${id("case")})`)}${bar(-79.5, -145.5, 159, 125, 15.5, "none", `stroke="url(#${id("rim")})"`)}${bar(-71, -137, 142, 108, 9, "#080b10", 'stroke="#000" stroke-opacity=".6"')
      }<g data-k="glass" opacity="0">${bar(-71, -137, 142, 108, 9, `url(#${id("glass")})`)}${bar(-71, -137, 142, 108, 9, `url(#${id("lit")})`)}</g>`;
  };
  const floor = (x0, x1, m, c, left) => { const id = `knock-floor${m}`; return `<defs>${ramp(id, [x0, 0, x1, 0], [[0, c, left ? .12 : 0], [n((m - x0) / (x1 - x0)), c, .8], [1, c, left ? 0 : .12]])}</defs><rect x="${x0}" y="${F - .5}" width="${x1 - x0}" height="1" fill="url(#${id})"/>`; };
  // the pixels of its body, lit once
  const skinAt = (T, l) => { const k = Math.min(.9999, Math.max(0, l * .88)) * 5, i = Math.floor(k); return tone(T.skin[i], T.skin[i + 1], k - i); };
  const lightAt = (x, y) => { const nx = (x - 6) / 7.2, ny = (y - 4.6) / 6.2; let l = .1 + .98 * Math.max(0, -.42 * nx - .6 * ny + .68 * Math.sqrt(Math.max(0, 1 - nx * nx - ny * ny))); if (!isPx(x, y - 1)) l += .16; if (!isPx(x - 1, y)) l += .05; if (!isPx(x, y + 1)) l -= .14; if (x === 6 && y <= 3) l -= .3; return l; };
  const body = (T, side) => image(picture(17, 14, Math.ceil(U * sharp), a => {
    a.translate(2, 2); a.fillStyle = T.dark; a.beginPath(); for (let y = 0; y < 10; y++) for (let x = 0; x < 13; x++) if (isPx(x, y)) a.rect(x - .4, y - .4, 1.8, 1.8); a.fill();
    for (let y = 0; y < 10; y++) for (let x = 0; x < 13; x++) if (isPx(x, y)) { const w = Math.max(0, side > 0 ? x - 9 : 3 - x) / 3 * (y > 2 && y < 9 ? 1 : .4); a.fillStyle = ink(tone(skinAt(T, lightAt(x, y)), T.rim, .34 * w * w)); a.fillRect(x, y, 1, 1); }
  }), n(-8.5 * U), n(-7 * U), n(17 * U), n(14 * U));
  const square = (r, fill, k = "") => `<rect x="${n(-r * U)}" y="${n(-r * U)}" width="${n(2 * r * U)}" height="${n(2 * r * U)}" fill="${fill}" ${k}/>`, line = (k, w, c, more = "") => `<path data-k="${k}" d="" stroke="${c}" stroke-width="${n(w * U)}" ${more}/>`;
  // a limb moves once and is drawn twice, first wide and dark, then in its colour; short: how much earlier the colour begins to be seen
  const limb = (T, k, dark, colour, w, short = 0) => { const id = `knock-${k}${T === GREY ? 0 : 1}`; return [`<g stroke="${T.dark}" stroke-width="${n(dark * U)}"><path data-k="${k}" id="${id}" d=""/></g>`, `<use href="#${id}" stroke="${colour}" stroke-width="${n(w * U)}" ${short ? `stroke-dasharray="0 ${n(short * U)} 999"` : ""}/>`]; };
  const arm = (T, i, z) => `<g data-k="arm${z}${i}" display="none">${limb(T, `limb${z}${i}`, 1.75, T.arm, .95).join("")}<g data-k="hand${z}${i}" transform=""><g data-k="wrist${z}${i}" transform=""><g data-k="grip${z}${i}" transform="">${square(1.9, T.dark)}${square(1.5, T.hand)}${square(.5, T.dark, `data-k="palm${z}${i}"`)}</g></g></g></g>`;
  const creature = (T, side, sleeps) => `<g data-k="all" opacity="1" transform="" fill="none">${[0, 1].map(pass => [0, 1].map(i => limb(T, "leg" + i, 2.8, T.legs[i], 2, .4)[pass]).join("")).join("")}${sleeps ? arm(T, 0, "under") + arm(T, 1, "under") : ""
    }<g data-k="at" transform=""><g data-k="lean" transform=""><g data-k="squash" transform="">${body(T, side)}<g data-k="look" transform="">${line("eye", 1.03, T.ink, `id="knock-eye${side}"`)}<use href="#knock-eye${side}" transform="matrix(-1 0 0 1 ${n(.03 * U)} 0)" stroke="${T.ink}" stroke-width="${n(1.03 * U)}"/>${line("spark", .9, "rgb(214,250,255)", `id="knock-spark${side}" stroke-opacity=".9"`)}<use href="#knock-spark${side}" x="${6 * U}" stroke="rgb(214,250,255)" stroke-opacity=".9" stroke-width="${n(.9 * U)}"/></g></g></g></g>${arm(T, 0, "")}${arm(T, 1, "")}</g>`;
  const ZED = [[0, 0], [1, 0], [2, 0], [3, 0], [4, 0], [3, 1], [2, 2], [1, 3], [0, 4], [1, 4], [2, 4], [3, 4], [4, 4]].map(([x, y]) => `M${x} ${y}h1.015v1.015h-1.015z`).join("");
  // what the three lines of the right screen lie on: its glass while it works, at the left and at the right end of a line
  const X0 = MR - 1, X1 = MR + 58, HOT = [[130, 88, 74], [85, 58, 50]];
  const DRAWING = [
    `<g data-k="halo" opacity="0">${HALO[0]}</g><g opacity=".9">${POOL[0]}</g>${floor(48, 404, ML, [206, 214, 246], true)}<g data-k="case" transform=""><g data-k="turn" transform="">${computer(ML, -1, [112, 126, 176], [196, 206, 240], 1)}</g></g>${creature(GREY, 1, false)
    }<g data-k="rays" opacity="0" transform="" stroke="#fff" stroke-width="3.4" stroke-linecap="round"><g transform="rotate(${n(-2.55 * 360 / TAU)})"><path data-k="ray" id="knock-ray" d=""/></g>${[-1.95, -1.35, -.75].map(b => `<use href="#knock-ray" transform="rotate(${n(b * 360 / TAU)})"/>`).join("")}</g>${[0, 1, 2].map(i => `<g data-k="drop${i}" opacity="0" transform=""><path d="M-5.76 -3.46h11.52v9.79h-11.52zM-2.88 -9.79h5.76v6.91h-5.76z" fill="#8cc4f5"/></g>`).join("")}`,
    `<g data-k="halo" opacity="0">${HALO[1]}</g><g data-k="pool" opacity="0">${POOL[1]}</g>${floor(434, 790, MR, [255, 214, 182], false)}<g data-k="case" transform="">${computer(MR, 1, [236, 116, 70], [255, 200, 140], 1.35)}</g><defs>${ramp("knock-bar", [X0, 0, X1, 0], [[0, over([255, 168, 104], HOT[0]), .9], [1, over([255, 240, 224], HOT[1])]])}</defs>${
      ROWS.map((y, i) => `<g data-k="job${i}" opacity="0"><path d="M${X0} ${y}H${X1}" stroke="rgb(255,226,205)" stroke-opacity=".16" stroke-width="3" stroke-linecap="round"/><g data-k="glow${i}" transform=""><g data-k="glowsize${i}" transform="" opacity=".9">${i ? '<use href="#knock-sun"/>' : SUN.replace("<image", '<image id="knock-sun"')}</g></g><path data-k="done${i}" d="" stroke="url(#knock-bar)" stroke-width="3" stroke-linecap="round"/><circle data-k="tip${i}" cx="0" cy="${y}" r="2.6" fill="#fff"/></g>`).join("")
    }${creature(CYAN, -1, true)}${[0, 1, 2].map(i => `<g data-k="z${i}" opacity="0" transform=""><g data-k="zsize${i}" transform=""><path d="${ZED}" fill="#9fdde6"/></g></g>`).join("")}`,
  ];
  // the words over it. A number that runs is made of its digits: every one stands on whole screen pixels, so that all of a size share ten pictures.
  // wide: how far it is from one sign to the next on the board; room: how wide the picture of a digit is
  const whole = wide => { let at = 0; const ends = wide.map(w => Math.round((at += w) * sharp) / sharp); return ends.map((x, i) => x - (ends[i - 1] ?? 0)); };
  const cells = (name, wide, room) => whole(wide).map((w, i) => { const digit = w > 20 && !(i === 0 && name !== "t"); return `<span class="c" data-part="pic" data-k="${name}${i}" ${digit ? 'data-cell=""' : ""} style="width:${digit ? room : n(w)}px;margin-right:${digit ? (w - room).toFixed(3) : 0}px"></span>`; }).join("");
  const CLOCK = [[24.31, 24.31, 10.3, 24.31, 24.31], [29.7, 29.7, 12.52, 29.7, 29.7]], COSTS = [25.34, 24.31, 6.14, 24.31, 24.31];
  const WORDS = [
    `<div class="bub a" data-part="pic" data-k="q">Build done yet?</div><div class="scr" data-part="group" data-k="screen" style="left:${ML - 71}px"><div class="w" data-part="pic" data-k="word">Not yet.</div></div>
     <div class="num old2" data-part="group" data-k="clock">${cells("t", CLOCK[0], 28)}<small data-part="pic">min</small><span class="p" data-part="group" data-k="price" style="left:${ML - 124}px">${cells("p", COSTS, 28)}<span class="p" data-part="group" data-k="flash" style="left:0;color:#fff">${cells("f", COSTS, 28)}</span></span></div><div class="cap" data-part="pic" data-k="cap" style="left:48px">without Bello</div>`,
    `<div class="bub b" data-part="group" data-k="says"><div class="paper" data-part="box" data-k="paper"></div><div class="tail" data-part="pic"></div><span data-part="pic" data-k="s0">Do all three.</span><span data-part="pic" data-k="s1">Wake me after.</span></div>
     <div class="scr" data-part="group" data-k="screen" style="left:${MR - 71}px">${JOBS.map((job, k) => `<div class="j" data-part="pic" data-k="j${k}" style="top:${11 + 29 * k}px">${job}</div>`).join("")}<div class="w" data-part="pic" data-k="word">All done.</div></div>
     <div class="num new2" data-part="group" data-k="clock">${cells("t", CLOCK[1], 34)}<small data-part="pic">min</small><span class="p" data-part="group" data-k="price" style="left:213px"><span data-part="pic">$3.81</span></span></div><div class="cap" data-part="pic" data-k="cap" style="left:441px;color:#a9e9f1">with Bello</div>`,
  ];
  const [A, B] = [...places].map((root, i) => {
    root.classList.add("knock"); root.innerHTML = `<svg data-part="drawing" width="838" height="536" viewBox="0 0 838 536" fill="none">${DRAWING[i]}</svg>${WORDS[i]}`;
    const named = Object.fromEntries([...root.querySelectorAll("[data-k]")].map(e => [e.dataset.k, e]));
    return { set: (k, all) => { for (const name in all) { const v = String(all[name]); if (named[k].getAttribute(name) !== v) named[k].setAttribute(name, v); } }, see: (k, a) => { named[k].style.opacity = a.toFixed(3); },
      css: (k, all) => Object.assign(named[k].style, all), write: (k, s) => { if (named[k].textContent !== s) named[k].textContent = s; }, tell: (k, s, count) => { s = s.padStart(count); for (let i = 0; i < count; i++) { const e = named[k + i]; e.style.display = s[i] === " " ? "none" : ""; if (e.textContent !== s[i]) e.textContent = s[i]; } } };
  });
  const move = (x, y) => `translate(${n(x)} ${n(y)})`, spin = r => `rotate(${n(r * 360 / TAU)})`, size = (x, y = x) => `scale(${+x.toFixed(4)} ${+y.toFixed(4)})`, points = (...v) => v.map(n).join(" ");
  function act({ set }, T, x, p) {
    const sx = 1 + p.q * .7, sy = 1 - p.q, cr = Math.cos(p.r), sr = Math.sin(p.r), from = (a, b) => [p.c[0] + a * cr - b * sr, p.c[1] + a * sr + b * cr];
    set("all", { transform: move(x, F) });
    p.f.forEach(([fx, fy], i) => { const [hx, hy] = from((i ? 1 : -1) * 2.6 * sx, 3.9 * sy), d = Math.hypot(fx - hx, fy - hy) || 1; set("leg" + i, { d: `M${points((fx + (fx - hx) / d * .4) * U, (fy + (fy - hy) / d * .4) * U)}L${points(hx * U, hy * U)}` }); });
    set("at", { transform: move(p.c[0] * U, p.c[1] * U) }); set("lean", { transform: spin(p.r) }); set("squash", { transform: size(sx, sy) });
    [0, 1].forEach(i => {
      const s = i ? 1 : -1, [hx, hy] = p.h[i], [x0, y0] = from(s * 6 * sx, .6 * sy), mx = (x0 + hx) / 2 + p.e[i][0], my = (y0 + hy) / 2 + p.e[i][1], a = Math.atan2(hy - my, hx - mx), f = p.fist[i], under = p.bh[i] > .5;
      const d = `M${points(x0 * U, y0 * U)}Q${points(mx * U, my * U, (hx - Math.cos(a) * 1.3) * U, (hy - Math.sin(a) * 1.3) * U)}`, turn = s > 0 ? a : (a + TAU) % TAU - Math.PI; // the hand of the left arm must not turn over when the angle starts anew
      for (const z of T === CYAN ? ["under", ""] : [""]) {
        set(`arm${z}${i}`, { display: under === (z === "under") ? "inline" : "none" }); set(`limb${z}${i}`, { d });
        set(`hand${z}${i}`, { transform: move(hx * U, hy * U) }); set(`wrist${z}${i}`, { transform: spin(mix(turn * .25 + p.r * .5, a * .35, f)) }); set(`grip${z}${i}`, { transform: size(1 + .12 * f) }); set(`palm${z}${i}`, { fill: f > .5 ? T.palm : T.dark });
      }
    });
    // the face: the left eye, three pixels wide. The other one is its reflection, and the spark in it stands at the same place.
    const [ex, ey] = p.k, lid = clamp(p.lid), top = (1 - lid) * 1.7, h = mix(1, 3, lid), joy = p.joy > .5, stroke = (x, y, h) => `M${points((x - 4.5) * U, (y - 1) * U)}v${n(h * U)}`;
    set("look", { transform: move(ex * U, ey * U) });
    set("eye", { d: [0, 1, 2].map(c => { const cut = lid > .3 && (p.brow > .5 && c === 2 || p.brow < -.5 && c === 0) ? 1 : 0; return joy ? stroke(c + .515, c === 1 ? 1 : 2, 1.03) : stroke(c + .515, top + cut, h - cut); }).join("") });
    set("spark", { display: lid > .6 && !joy ? "inline" : "none", d: stroke((ex > .2 ? 1.7 : .35) + .45, top + (p.brow > .5 ? 1.2 : .35), .9) });
  }

  const say = q => { const s = Math.round(q * 2546); return Math.floor(s / 60) + ":" + String(s % 60).padStart(2, "0"); };
  return now => {
    const t = (now + OPENS) % LOOP, rest = t < 2.75, gone = rest ? 1 - ease(between(t, 2.3, 2.65)) : 1, run = rest ? t + LOOP : t, q = rest ? 1 : clamp((t - T0) / S), up = rest ? gone : ease(between(t, 2.75, 3.15)), said = rest ? gone : ease(between(t, T0 - .1, T0 + .15)), stays = rest ? gone : 1;
    const k = KNOCK.findLastIndex(at => run >= at), since = k < 0 ? 9 : run - KNOCK[k], shock = Math.exp(-since / .1), answered = k >= 0 && since >= reply(k), fresh = answered ? Math.exp(-(since - reply(k)) / .14) : 0, known = k < 0 ? "" : answered ? (DONE.includes(k) ? "Done." : "Not yet.") : k === 0 || DONE.includes(k - 1) ? "" : "Not yet.";
    const on = rest ? 1 : ease(between(t, LIT, LIT + .3)), all = rest || t >= HALF ? 1 : 0, bell = rest || t < HALF ? 0 : Math.exp(-(t - HALF) / .3), busy = rest ? 0 : on * (1 - ease(between(t, HALF - .05, HALF + .12))), show = v => ({ opacity: +clamp(v).toFixed(3) });
    // the light, and the computers; the left one shakes when it is hit
    A.set("halo", show(up * (.42 + .3 * fresh - .2 * shock))); B.set("halo", show(up * (.25 + .5 * on + .25 * all * (.55 + .45 * bell)))); B.set("pool", show(.75 + .25 * on));
    const dx = 7 * shock * Math.cos(since * 52), turn = .024 * shock * Math.cos(since * 44), ring = bell * Math.sin((t - HALF) * 46) * 1.6;
    A.set("case", { transform: move(ML + dx, F) }); A.set("turn", { transform: spin(turn) }); A.set("glass", show(up * (.55 + .5 * fresh + .5 * shock))); A.css("screen", { translate: `${n(dx)}px 0`, rotate: `${n(turn * 360 / TAU)}deg` });
    B.set("case", { transform: move(MR + ring, F) }); B.set("glass", show(up * (.16 + .62 * on + .25 * all + .5 * bell))); B.css("screen", { translate: `${n(ring)}px 0` });
    // three lines that fill
    JOBS.forEach((_, i) => {
      const a = busy * ease(between(t, LIT + .14 * i, LIT + .14 * i + .25)), p = clamp((t - LIT - .14 * i) / (T0 + ENDS[i] * S - LIT - .14 * i)), x = mix(X0, X1, p);
      B.set("job" + i, show(a)); B.set("done" + i, { d: `M${X0} ${ROWS[i]}L${n(x)} ${ROWS[i]}` }); B.set("glow" + i, { transform: move(x, ROWS[i]) }); B.set("tip" + i, { cx: n(x) }); B.set("glowsize" + i, { transform: size(p >= 1 ? .1 : .16) }); B.see("j" + i, a);
    });
    // the two creatures
    const dozing = bello(run), a = grey(run), b = mirror(dozing); for (const P of [A, B]) P.set("all", show(gone)); act(A, GREY, XL + (a.go ?? 0) * U, a); act(B, CYAN, XR - (b.go ?? 0) * U, b);
    // the knock itself: short rays from the fist, and drops of sweat, the more tired the more
    { const u = clamp(since / .22), x = XL + 11.2 * U, y = F - mix(10.6, 10, clamp(k / NK)) * U, r0 = 23 + 19.8 * u, r1 = r0 + 17 * (1 - .4 * u);
      A.set("rays", { ...show(.95 * (1 - u) * stays), transform: move(x, y) }); A.set("ray", { d: `M${n(r0)} 0H${n(r1)}` }); }
    { const w = ease((run - T0 - 3.4) / 6.6), s = Math.min(since, .5) + .03, wet = k > 4 && since < .5;
      [[-4.5, -13.6, -13, -12], [-1.5, -14.6, -5, -17], [-7, -10.5, -15, -5]].forEach(([a, b, vx, vy], i) => A.set("drop" + i, { ...show(wet && (i < 2 || k > 9) ? stays * clamp((.5 - since) * 5) : 0), transform: move(XL + (a + 2 * w + (vx + (k * 37 % 5 - 2) * 1.6) * s) * U, F + (b + vy * s + 34 * s * s) * U) })); }
    // z z z
    const doze = dozing.doze ?? 0; for (let i = 0; i < 3; i++) { const u = (t * 6 / LOOP + i / 3) % 1; B.set("z" + i, { ...show(doze > .5 ? gone * (doze - .5) * 2 * Math.min(1, u * 6) * Math.min(1, (1 - u) * 3) : 0), transform: move(XR + 36 + 36 * u + 5 * Math.sin(u * 7 + i), F - 124 - 82 * u) }); B.set("zsize" + i, { transform: size(mix(2.4, 5.2, u)) }); }
    // the words
    const ask = k < 0 ? (t > KNOCK[0] - .12 && !rest ? 0 : -1) : run > (KNOCK[k + 1] ?? 1e9) - .12 ? k + 1 : k, last = ask < 0 ? 9 : run - KNOCK[ask] + .12, closed = k >= 0 && ask === k && DONE.includes(k) && k < NK - 1 ? 1 - ease(between(since, reply(k) + .45, reply(k) + .65)) : 1;
    A.write("q", ASK(Math.max(0, ask)) + " done yet?"); A.see("q", ask < 0 ? 0 : stays * closed * (ask === 0 || DONE.includes(ask - 1) ? ease(last / .12) : 1)); A.css("q", { scale: (1 + .09 * Math.exp(-Math.max(0, last - .06) / .1) * Math.min(1, last / .06)).toFixed(3) });
    A.write("word", known || "Not yet."); A.see("word", known ? stays * (answered ? 1 : .8 + .2 * (1 - ease(since / .1))) : 0); A.css("word", { scale: (1 + .14 * fresh).toFixed(3), color: known === "Done." ? "#ffffff" : "#dfe4f5" });
    const two = ease(between(t, T0 + 1, T0 + 1.18)); B.see("says", rest ? 0 : ease(between(t, T0 + .08, T0 + .24)) * (1 - ease(between(t, T0 + 2.3, T0 + 2.55)))); B.css("says", { scale: mix(.8, 1, back(between(t, T0 + .08, T0 + .4))).toFixed(3) });
    B.css("paper", { height: mix(42, 72, two).toFixed(1) + "px" }); B.css("s0", { translate: `0 ${mix(30, 0, two).toFixed(1)}px` }); B.see("s1", ease(between(t, T0 + 1.08, T0 + 1.24)));
    B.see("word", rest ? gone : ease(between(t, HALF + .04, HALF + .14))); B.css("word", { scale: (1 + .16 * bell).toFixed(3) });
    const jump = k < 0 ? 0 : Math.exp(-since / .13), hop = rest || t < KNOCK[0] ? 0 : Math.exp(-(t - KNOCK[0]) / .13), price = "$" + PRICE(Math.max(0, k)).toFixed(2);
    A.tell("t", say(q), 5); B.tell("t", say(Math.min(.5, q)), 5); for (const P of [A, B]) { P.see("clock", said); P.see("cap", said); }
    A.tell("p", price, 5); A.tell("f", price, 5); A.see("price", rest || k >= 0 ? 1 : 0); A.see("flash", Math.min(1, 1.6 * jump)); A.css("price", { translate: `0 ${n(k < 0 ? 0 : -9 * Math.sin(Math.PI * clamp((since - .05) / .2)))}px`, scale: (1 + .17 * jump).toFixed(3) });
    B.see("price", rest ? 1 : ease(between(t, KNOCK[0] - .02, KNOCK[0] + .06))); B.css("price", { translate: `0 ${n(-7 * hop)}px`, scale: (1 + .12 * hop).toFixed(3) });
  };
};
