// The log distiller of feed-05-features: a test log shrinks to the two lines that matter, and the lines that it loses rise out of it and
// fade in the frame of the old window. The board LogB2, taken apart for tools/drawn_svg.py (data-part). It opens on the short log.
//   distiller(root, how) -> draw(second), a loop of 8 seconds
// how: left, width, foot (the lower edge) of the window, bar (its title), row (a line), pad (over and under the lines), step (between the lines
// that have risen), and rail: x of the mark that measures the window, if it has one.
window.distiller = (root, { left, width, foot, bar, row, pad, step, rail }) => {
  const ROWS = [["test_add_item", 15], ["test_remove_item", 12], ["test_empty_cart", 13], ["test_quantity", 15], ["test_login", 18], ["test_reset_password", 9], ["test_sort_by_price", 10], null, null,
                ["test_paging", 17], ["test_address", 16], ["test_shipping", 15], ["test_tax", 20], ["test_receipt", 16], ["test_refund", 17], ["test_export", 17]];
  const LIGHT = [0, 0, 0, 0, 0, 0, .144, .232, .32, .408, .496, .584, .672, .76], BLUR = [2.4, 2.4, 2.4, 2.4, 2.4, 2.4, 2.4, 2.4, 2, 1.6, 1.2, .8, .4, 0];   // of a line that has risen, and on its way
  const steps = blur => [0, ...(blur > 1 ? [.4, .7, 1] : blur > .5 ? [.6, 1] : blur ? [1] : [])];  // a blur grows and goes through pictures of it, each fading into the next
  const share = (of, b) => {                                                                       // how much of each picture makes the blur b
    const k = Math.max(0, of.findLastIndex((x, j) => x <= b && j < of.length - 1)), f = of.length > 1 ? (b * b - of[k] ** 2) / (of[k + 1] ** 2 - of[k] ** 2) : 0;
    return of.map((_, j) => j === k ? (1 - f) / (1 - .45 * f) : j === k + 1 ? f : 0);              // the one below goes a little later, so that nothing dims
  };
  const FULL = ROWS.length * row, SMALL = 2 * row, AT = 7 * row, CHROME = bar + 2 * pad, HIGH = CHROME + FULL, LOW = CHROME + SMALL, TOP = foot - HIGH, FIRST = TOP + bar + pad, T0 = 3.3, T1 = 5.3, END = 7.6;
  const cl = (v, a = 0, b = 1) => Math.min(b, Math.max(a, v)), mix = (a, b, p) => a + (b - a) * p, seg = (t, a, b) => cl((t - a) / (b - a));
  const io = v => (v = cl(v)) < .5 ? 4 * v * v * v : 1 - (2 - 2 * v) ** 3 / 2, soft = v => (v = cl(v)) * v * (3 - 2 * v);
  const rise = u => 1 - (1 + 1.9 * u) * Math.exp(-1.9 * u);                                      // starts slowly, rises, hangs still
  const add = (html, into = root) => { into.insertAdjacentHTML("beforeend", html); return into.lastElementChild; };
  const words = ([name, dots]) => `${name} <u>${".".repeat(dots)}</u> <span class="ok">ok</span>`, at = (x, y, w, h) => `left:${x}px;top:${y}px;width:${w}px;height:${h}px`;

  const ghost = add(`<div class="ghost" data-part="pic" aria-hidden="true" style="${at(left + 10, TOP, width - 20, HIGH - LOW + 6)}"></div>`), lines = [];
  ROWS.forEach((words_, i) => { if (words_) lines.push({ words: words(words_), y: i * row }); });
  lines.forEach((l, i) => {
    l.from = FIRST + l.y; l.to = foot - LOW - 5 - step * (lines.length - i); l.light = LIGHT[i]; l.starts = T0 + .12 + i * .13; l.steps = steps(BLUR[i]);
    l.free = add(`<div class="r f" data-part="group" aria-hidden="true" style="${at(left + 8, l.from, width - 16, row)}">${l.steps.map(k => `<div class="r" data-part="pic"${k ? ` data-soft="${(BLUR[i] * k).toFixed(2)}" style="filter:blur(${(BLUR[i] * k).toFixed(2)}px)"` : ""}>${l.words}</div>`).join("")}</div>`);
  });
  // the window: its lower end stands still, all that is above it goes up and down and is cut off there; a strip under the two hides where they meet
  add(`<i data-part="box" style="${at(left + 1, foot - 52, width - 2, 4)};background:#0c1016"></i>`);
  const piece = (high, top, title = "") => `<div class="slice" style="${at(0, 0, width + 96, high)}"><div class="win" style="${at(48, top, width, 1200)}">${title}</div></div>`;
  add(`<div data-part="pic" style="${at(left - 48, foot - 50, width + 96, 110)}">${piece(110, -1150)}</div>`);
  const upper = add(`<div data-part="clip" style="${at(left - 48, TOP - 48, width + 96, HIGH - 2)}"><div data-part="pic" style="${at(0, 0, width + 96, HIGH - 2)}">${piece(HIGH - 2, 48, `<div class="top"><i></i><i></i><i></i><b>test.log</b></div>`)}</div></div>`).firstElementChild;
  const kept = add(`<div class="kept" data-part="pic" style="${at(left + 8, FIRST, width - 16, SMALL)}"><div class="r k">test_discount <u>.............</u> <span class="no">FAIL</span></div><div class="r k" style="top:${row}px">  expected 90, got 100</div></div>`);
  for (const l of lines) l.inside = add(`<div class="r" data-part="pic" style="${at(left + 8, FIRST + l.y, width - 16, row)}">${l.words}</div>`);
  const mark = rail && add(`<div class="mark" data-part="group"><div data-part="clip" style="${at(rail, TOP, 10, HIGH - 1.5)}"><div data-part="group"><i data-part="box" style="${at(0, 0, 10, 1.5)}"></i><i data-part="box" style="${at(8.5, 1.5, 1.5, HIGH)}"></i></div></div><i data-part="box" style="${at(rail, foot - 1.5, 10, 1.5)}"></i></div>`);
  const $ = id => root.querySelector(`[data-k="${id}"]`), down = (e, y) => { e.style.transform = `translateY(${y.toFixed(3)}px)`; };

  return t => {
    const back = t < 3, p = back ? io(seg(t, 1.8, 2.5)) : 1 - soft(seg(t, T0, T1)), h = mix(SMALL, FULL, p), top = FULL - h, keep = Math.max(AT, top), gone = 1 - seg(t, 1.6, 1.88);     // top: the upper edge of the window
    down(upper, top); down(kept, keep);                                                           // the lines that stay ride down under it
    lines.forEach((l, i) => {
      l.inside.style.opacity = (l.y < AT ? soft((l.y - top + 7) / 7) : soft((l.y - keep - SMALL + 7) / 7)).toFixed(3);
      const u = back ? 9 : Math.max(0, t - l.starts), s = back ? 1 : cl(rise(u) / rise(END - l.starts)), b = 4 * s * (1 - s);
      down(l.free, (l.to - l.from) * s);
      l.free.style.opacity = (soft((mix(l.from, l.to, s) - TOP - bar + 2) / row) * (back ? l.light * gone : u ? mix(1, l.light, s) : 0)).toFixed(3);      // gone before they reach the upper end
      share(l.steps, b).forEach((v, j) => l.free.children[j].style.opacity = v.toFixed(3));
    });
    const much = Math.round(mix(4, 40, p)) + " KB"; if ($("n").textContent !== much) $("n").textContent = much;
    if (mark) { down($("out"), -(h - SMALL) / 2); down(mark.querySelector("[data-part=group]"), top); }
    $("out").style.opacity = back ? gone : soft(seg(t, 3.1, 3.4)); if (mark) mark.style.opacity = $("out").style.opacity;
    $("halo").style.opacity = 1 - p * .5; ghost.style.opacity = back ? gone : cl((1 - p) * 4);     // the frame of the old window stays as a trace
  };
};
