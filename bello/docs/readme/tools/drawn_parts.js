// Takes a card apart that draws its own moments (window.renderAt), for drawn_svg.py. capture.mjs --parts runs it in the page.
// The page marks everything that moves, and everything that lies over it, with data-part:
//   pic    a picture, with as many looks as it takes on while the loop runs; a canvas gives its own pixels, all else is photographed.
//          data-soft="2.4": it is blurred by so many pixels, and keeps only as many as that needs
//   box    a flat rectangle with its border: stays a drawing, and may grow
//   glow   a round light, one radial-gradient: stays a drawing
//   clip   a window: what is in it is seen only between its edges
//   group  nothing of its own: the parts in it move and fade together
// A part that lies in another one moves with it. All that is not marked stands still and lies under the parts: one picture, "base".
// For one loop (window.LOOP, in seconds) every part is looked at 60 times a second: where it is, how clear, and which of its looks it has.
(() => {
  const main = document.querySelector("main"), N = Math.round(window.LOOP * 60), { width: W, height: H } = main.getBoundingClientRect();
  const nodes = [...main.querySelectorAll("[data-part]")], number = new Map(nodes.map((e, i) => [e, i]));
  const up = nodes.map(e => number.get(e.parentElement.closest("[data-part]")) ?? -1), sheet = document.head.appendChild(document.createElement("style"));
  const STILL = "[data-part] { transform: none !important; translate: none !important; opacity: 1 !important } [data-shown] { visibility: visible !important }";
  const round = v => Math.round(v * 1000) / 1000, even = v => 2 * Math.floor(v / 2), zoom = e => e.currentCSSZoom || 1, pack = list => (list.every(v => v === list[0]) ? list.slice(0, 1) : list);
  // the pixels of a canvas: read again only when something was drawn on it
  const read = new Map(), paint = CanvasRenderingContext2D.prototype;
  for (const how of ["fillRect", "clearRect"]) { const own = paint[how]; paint[how] = function (...where) { read.delete(this.canvas); return own.apply(this, where); }; }
  const pixels = c => read.get(c) ?? read.set(c, c.toDataURL()).get(c);
  // what a part shows, without the parts inside it and without the way it moves
  const look = e => {
    if (e.tagName === "CANVAS") return pixels(e);
    const copy = e.cloneNode(true); copy.querySelectorAll("[data-part]").forEach(x => x.remove());
    for (const p of ["opacity", "transform", "translate", "left", "top", "visibility"]) copy.style.removeProperty(p);
    return getComputedStyle(e).color + copy.outerHTML + [...e.querySelectorAll("canvas")].filter(c => c.closest("[data-part]") === e).map(pixels).join();
  };
  let parts;
  window.parts = () => {
    parts = nodes.map((e, i) => {
      const s = getComputedStyle(e), css = {}, large = v => (parseFloat(v) || 0) * zoom(e);
      if (e.dataset.part === "box") Object.assign(css, { fill: s.backgroundColor, border: large(s.borderTopWidth), stroke: s.borderTopColor });
      if (e.dataset.part === "glow") css.image = s.backgroundImage;
      return { kind: e.dataset.part, up: up[i], soft: large(e.dataset.soft), canvas: e.tagName === "CANVAS", radius: large(s.borderTopLeftRadius), origin: s.transformOrigin.split(" ").slice(0, 2).map(large), css, x: [], y: [], w: [], h: [], scale: [], opacity: [], look: [], looks: [], keys: new Map() };
    });
    for (let k = 0; k <= N; k++) {
      window.renderAt(k / 60);
      nodes.forEach((e, i) => {
        const p = parts[i], s = getComputedStyle(e), b = e.getBoundingClientRect(), z = s.transform === "none" ? 1 : +s.transform.slice(7).split(",")[0];
        const clear = s.visibility === "hidden" || s.display === "none" ? 0 : round(+s.opacity); p.seen = clear > 0 && (up[i] < 0 || parts[up[i]].seen);
        p.x.push(round(b.left - p.origin[0] * (1 - z))); p.y.push(round(b.top - p.origin[1] * (1 - z))); p.w.push(round(b.width / z)); p.h.push(round(b.height / z)); p.scale.push(round(z)); p.opacity.push(clear);
        let n = p.look.at(-1) ?? 0;
        if (p.seen) { const key = p.kind === "pic" ? look(e) : ""; if (!p.keys.has(key)) { p.keys.set(key, p.looks.length); p.looks.push({ at: k / 60, data: p.canvas ? key : undefined }); } n = p.keys.get(key); }
        p.look.push(n);
      });
    }
    // where a part lies when nothing moves it: there its picture is taken, with room for its shadow, from whole screen pixels to whole screen pixels
    // even at a scale of 1.5 (capture.mjs has 400 pixels more under the page, for what comes up from there)
    sheet.textContent = STILL;
    nodes.forEach((e, i) => { for (const l of parts[i].looks) {
      window.renderAt(l.at); const b = e.getBoundingClientRect(), room = 48 * zoom(e), left = Math.max(0, even(b.left - room)), top = Math.max(0, even(b.top - room));
      l.home = [round(b.left), round(b.top), round(b.width), round(b.height)]; l.piece = [left, top, Math.min(W, even(b.right + room + 2)) - left, Math.min(H + 400, even(b.bottom + room + 2)) - top];
    } });
    const names = parts.flatMap((p, i) => (p.kind === "pic" && !p.canvas ? p.looks.map((_, j) => `${i}-${j}`) : []));
    return { parts: ["base", ...names], loop: window.LOOP, size: [W, H], nodes: parts.map(({ keys, seen, x, y, w, h, scale, opacity, look, ...p }) => ({ ...p, x: pack(x), y: pack(y), w: pack(w), h: pack(h), scale: pack(scale), opacity: pack(opacity), look: pack(look) })) };
  };
  // one part alone on a clear ground, and the piece of the page that it is on
  window.showPart = name => {
    document.querySelectorAll("[data-shown]").forEach(e => delete e.dataset.shown);
    const base = name === "base", [i, j] = name.split("-").map(Number);
    window.renderAt(base ? 0 : parts[i].looks[j].at);
    for (const e of base ? [main, ...main.querySelectorAll("*")] : [nodes[i], ...nodes[i].querySelectorAll("*")]) { const p = e.closest("[data-part]"); if (base ? !p : p === nodes[i]) e.dataset.shown = ""; }
    sheet.textContent = STILL + "main:not([data-shown]), main :not([data-shown]) { visibility: hidden !important } [data-part=clip] { overflow: visible !important }" + (base ? "" : "html, body, main { background: transparent !important } main { overflow: visible !important }");
    return base ? [0, 0, W, H] : parts[i].looks[j].piece;
  };
})();
