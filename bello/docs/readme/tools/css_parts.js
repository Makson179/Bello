// Takes a card apart whose motion is made of CSS animations, for card_svg.py. capture.mjs --parts runs it in the page.
// Every animated HTML element becomes a picture of its own. Animated lines of a drawing stay a drawing and get SMIL animations here.
// All that stands still becomes one picture, "base", except what lies over a moving element: that goes to "over-N", N being the element.
window.parts = () => {
  const main = document.querySelector("main"), all = [main, ...main.querySelectorAll("*")], place = new Map(all.map((e, i) => [e, i]));
  const byElement = new Map();
  for (const a of document.getAnimations()) byElement.set(a.effect.target, [...(byElement.get(a.effect.target) || []), a]);
  const moving = [...byElement.keys()].sort((a, b) => place.get(a) - place.get(b));
  const timing = a => ({ delay: a.effect.getTiming().delay, duration: a.effect.getTiming().duration, frames: a.effect.getKeyframes().map(({ computedOffset, easing, opacity, transform, strokeDashoffset }) => ({ at: computedOffset, easing, opacity, transform, dash: strokeDashoffset })) });
  const animations = new Map(moving.map(e => [e, byElement.get(e).map(timing)]));
  document.head.append(Object.assign(document.createElement("style"), { textContent: "main *, main { animation: none !important } .is-moving { transform: none !important; opacity: 1 !important } .is-free { overflow: visible !important }" }));
  for (const e of moving) if (!(e instanceof SVGElement)) e.classList.add("is-moving");
  for (const e of all) if (getComputedStyle(e).maskImage !== "none") e.classList.add("is-masked");
  const box = e => { const r = e.getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; };
  const clipOf = e => { for (let p = e.parentElement; p && p !== main; p = p.parentElement) if (getComputedStyle(p).overflow !== "visible") return p; return null; };
  const seen = e => { const c = clipOf(e), [x, y, w, h] = box(c || e); return c ? [x, y, w, h] : [x - 12, y - 12, w + 24, h + 24]; };     // with room for a shadow
  const meet = (a, b) => a[0] < b[0] + b[2] && b[0] < a[0] + a[2] && a[1] < b[1] + b[3] && b[1] < a[1] + a[3];
  const areas = moving.map(seen), over = new Set();
  for (const e of all) {
    const owner = moving.findIndex(m => m === e || m.contains(e));
    if (owner >= 0) { e.dataset.part = "move-" + owner; continue; }
    let k = -1;
    moving.forEach((m, i) => { if (place.get(m) < place.get(e) && !e.contains(m) && meet(areas[i], box(e))) k = i; });
    e.dataset.part = k < 0 ? "base" : "over-" + k;
    if (k >= 0) over.add(k);
  }
  const list = moving.map((e, i) => e instanceof SVGElement ? { drawing: drawing(e, animations.get(e)) } : html(e, animations.get(e)));
  function html(e, a) {
    const c = clipOf(e), o = getComputedStyle(e).transformOrigin.split(" ").map(parseFloat), b = box(e);
    return { box: b, origin: [b[0] + o[0], b[1] + o[1]], clip: c && box(c), animations: a };
  }
  // the element inside copies of its groups, with the lengths of its dashes in real pixels instead of pathLength
  function drawing(e, [a]) {
    const root = e.ownerSVGElement, copy = e.cloneNode(true), shapes = [e, ...e.querySelectorAll("*")].filter(s => s.getTotalLength), copies = [copy, ...copy.querySelectorAll("*")].filter(s => s.getTotalLength);
    for (const c of [copy, ...copy.querySelectorAll("*")]) { c.removeAttribute("class"); c.removeAttribute("style"); c.removeAttribute("stroke-dashoffset"); c.removeAttribute("data-part"); }
    shapes.forEach((s, i) => {
      const f = s.getTotalLength() / (parseFloat(s.getAttribute("pathLength")) || s.getTotalLength()), n = v => +(parseFloat(v) * f).toFixed(2);
      copies[i].removeAttribute("pathLength"); copies[i].setAttribute("stroke-dasharray", s.getAttribute("stroke-dasharray").split(/[\s,]+/).map(n).join(" "));
      const m = document.createElementNS("http://www.w3.org/2000/svg", "animate");
      for (const [k, v] of Object.entries({ attributeName: "stroke-dashoffset", values: a.frames.map(k => n(k.dash)).join(";"), keyTimes: a.frames.map(k => +k.at.toFixed(5)).join(";"), dur: a.duration / 1000 + "s", begin: a.delay / 1000 + "s", repeatCount: "indefinite" })) m.setAttribute(k, v);
      copies[i].append(m);
    });
    let node = copy;
    for (let p = e.parentNode; p !== root; p = p.parentNode) { const g = p.cloneNode(false); g.removeAttribute("data-part"); g.append(node); node = g; }
    const text = new XMLSerializer().serializeToString(node), ids = new Set(), defs = [];
    const need = t => { for (const [, id] of t.matchAll(/url\(#([^)]+)\)/g)) if (!ids.has(id)) { ids.add(id); const d = root.querySelector("#" + id).cloneNode(true); for (const x of [d, ...d.querySelectorAll("*")]) x.removeAttribute("data-part"); const s = new XMLSerializer().serializeToString(d); defs.push([id, s]); need(s); } };
    need(text);
    // the fade at the sides: a mask-image on the drawing or on a box around it
    const m = root.getScreenCTM(), masks = [];
    for (let p = root; p !== main.parentElement; p = p.parentElement) if (p.classList.contains("is-masked")) masks.push({ image: getComputedStyle(p).maskImage, box: box(p) });
    return { text, defs, matrix: [m.a, m.b, m.c, m.d, m.e, m.f], masks };
  }
  return { parts: ["base", ...moving.flatMap((e, i) => [...(e instanceof SVGElement ? [] : ["move-" + i]), ...(over.has(i) ? ["over-" + i] : [])])], moving: list };
};
window.showPart = name => {
  let s = document.getElementById("one-part");
  if (!s) document.head.append(s = Object.assign(document.createElement("style"), { id: "one-part" }));
  s.textContent = `html, body${name === "base" ? "" : ", main"} { background: transparent !important } main, main * { visibility: hidden !important } [data-part="${name}"], main defs * { visibility: visible !important }`;
  // a hidden box does not fade what is in it, so the boxes that do stay, without anything of their own
  if (name !== "base") s.textContent += " main .is-masked { visibility: visible !important; background: none !important; border-color: transparent !important; box-shadow: none !important }";
  // a counter shows one line of its column through a small window: its picture needs the whole column
  for (const e of document.querySelectorAll(".is-free")) e.classList.remove("is-free");
  if (name.startsWith("move-")) for (let p = document.querySelector(`[data-part="${name}"]`).parentElement; p; p = p.parentElement) p.classList.add("is-free");
};
