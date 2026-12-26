// The chat of feed-05-saved: a run of Bello in the window of the Codex app, from the first letter to the card with what it saved. The board
// SavedB2, taken apart for tools/drawn_svg.py (data-part). It opens on the finished conversation, holds it for 2.5 seconds and then tells it.
//   chat(root, how) -> draw(second), a loop of 9 seconds
// feed-05-saved.css says how the things look, the page where they are. how: low and high (the window with an empty and with the whole
// conversation), lift (how much higher the input stands in a new chat), unit (a pixel of the mascot and of the tree), dots (screen pixels in a
// unit), steps (how tall they are), hop (from the middle step to the last), hand (where the pointer comes from, presses, goes to).
window.chat = (root, { low, high, lift, unit: U, dots, steps, hop, hand }) => {
  const TASK = "Add rate limiting. Run it with Bello.", SENT = 1.6, FIRST = 2, DONE = 4.1, PRESS = 5.55, HOLD = 2.5;
  const clamp = v => Math.min(1, Math.max(0, v)), ease = v => (v = clamp(v)) * v * (3 - 2 * v), mix = (a, b, p) => a + (b - a) * p;
  const svg = (body, name = "", box = "20 20") => `<svg class="${name}" viewBox="0 0 ${box}">${body}</svg>`, pic = (k, name, html, tag = "div") => `<${tag} class="${name}" data-part="pic" data-k="${k}">${html}</${tag}>`;
  const MAP = svg('<path d="M7 10h3M10 4.500v11M10 4.500h3M10 15.500h3"/><rect x="1.500" y="7.250" width="5.500" height="5.500" rx="1.200"/><rect x="13" y="1.750" width="5.500" height="5.500" rx="1.200"/><rect x="13" y="12.750" width="5.500" height="5.500" rx="1.200"/>') + "Open the map";
  const GO = { idle: ["go", svg('<path d="M10 16.500v-13M4.500 9 10 3.500 15.500 9"/>')], send: ["go on", svg('<path d="M10 16.500v-13M4.500 9 10 3.500 15.500 9"/>')], stop: ["go on", "<em></em>"] };

  root.innerHTML = `<div class="slice"><i class="shadow"></i></div><div class="under" data-part="clip"><div class="shade" data-part="pic" data-soft="6" data-k="shade"><div class="slice"><i class="shadow"></i></div></div></div>
<i class="app" data-part="box" data-k="app"></i><i class="ring" data-part="box" data-k="ring"></i>
<div class="bar" data-part="pic"><i></i><i></i><i></i>${svg('<rect x="2" y="3" width="16" height="14" rx="3"/><path d="M7.500 3v14"/>', "side")}${svg('<path d="M17 10.500V15a2.500 2.500 0 0 1-2.500 2.500H5A2.500 2.500 0 0 1 2.500 15V5.500A2.500 2.500 0 0 1 5 3h4.500M8 12l.6-2.600L15.700 2.300a1.400 1.400 0 0 1 2 2L10.600 11.400z"/>', "pen")}</div>
${pic("name", "name", "", "b")}${pic("project", "project", "shop-api", "span")}
${pic("me", "me", TASK)}
<div class="took" data-part="group" data-k="took"><i class="rule" data-part="box"></i>${pic("worked", "", "Worked for 2m 14s" + svg('<path d="M1.500 1.500 7 7l-5.500 5.500"/>', "", "9 14"), "span")}<span data-part="group" data-k="working">${pic("", "", "Working for ", "span")}${pic("time", "", "1s", "span")}</span></div>
<div class="card first" data-part="group" data-k="first"><i class="plate" data-part="box"></i><div class="tree" data-part="group" data-k="tree"></div><canvas class="man" data-part="pic" data-k="work"></canvas>${pic("solid", "map", MAP)}${pic("thin", "map thin", MAP)}</div>
<div class="view" data-part="clip" data-k="view">${pic("says", "says", "Done. 2 problems found and fixed.")}
<div class="card last" data-part="group" data-k="last"><i class="plate" data-part="box"></i><div class="inner" data-part="clip">
<div class="step was" data-part="group" data-k="s0"><i data-part="box"></i>${pic("", "", "without Bello", "b")}${pic("n0", "num", "$0.52", "span")}</div>
<div class="step now" data-part="group" data-k="s1"><i data-part="box"></i><i class="calm" data-part="box" data-k="calm"></i>${pic("", "", "this run", "b")}${pic("n1", "num", "$0.35", "span")}</div>
<div class="step next" data-part="group" data-k="s2"><i data-part="box" data-k="fill"></i>${pic("", "", "next run", "b")}${pic("", "saver", "shorter<br>test logs", "b")}${pic("switch", "switch", "", "u")}${pic("knob", "knob", "", "u")}${pic("n2", "num", "$0.32", "span")}</div>
</div><canvas class="man" data-part="pic" data-k="man"></canvas>${pic("", "map", MAP)}</div></div>
${pic("what", "what", "What should we work on?")}
<div class="ask" data-part="group" data-k="ask"><div class="field" data-part="pic">${svg('<path d="M10 3.500v13M3.500 10h13"/>', "plus")}<span>5.6 Sol</span>${svg('<path d="M4 7.500l6 6 6-6"/>', "down")}${svg('<rect x="7.200" y="2" width="5.600" height="10" rx="2.800"/><path d="M4 9.500a6 6 0 0 0 12 0M10 15.500V18"/>', "mic")}</div>
${pic("hint", "hint", "")}<div class="typed" data-part="clip" data-k="typed">${pic("text", "", TASK)}</div><i class="caret" data-part="box" data-k="caret"></i>${pic("go", "go", "")}</div>
<svg class="pointer" data-part="pic" data-k="pointer" viewBox="0 0 20 24"><path d="M2 1.500v17.200l4.500-4 2.900 6.700 3.300-1.500-2.900-6.500h6z" fill="#fff" stroke="#0d1117" stroke-width="1.600" stroke-linejoin="round"/></svg>`;

  const $ = id => root.querySelector(`[data-k="${id}"]`), clear = (id, v) => { $(id).style.opacity = v.toFixed(3); }, move = (id, x, y, more = "") => { $(id).style.transform = `translate(${x.toFixed(2)}px, ${y.toFixed(2)}px)${more}`; };
  const put = (id, html) => { const e = $(id); if (e.dataset.is !== html) e.innerHTML = e.dataset.is = html; };
  const show = (id, p, y = 14) => { clear(id, p); move(id, 0, y * (1 - p)); };

  // the mascot in pixels: standing, and typing with one hand or the other
  const HEAD = ["..bb.bb..", ".bbbbbbb.", ".beebeeb.", ".beebeeb."], HUE = { b: "#86e6ef", l: "#3ec2d2", e: "#0a2328", t: "#8b969d", v: "#5b666d", w: "#e8fcff" };
  const POSE = { stands: ["lbbbbbbbl", ".bbbbbbb.", "..l...l.."], left: [".ttttttt.", "ltttwttt.", "vvvvvvvvl"], right: [".ttttttt.", ".tttwtttl", "lvvvvvvvv"] };
  const pose = (id, how) => {
    const c = $(id); if (c.dataset.is === how) return; c.dataset.is = how; c.width = 9 * dots; c.height = 7 * dots;
    [...HEAD, ...POSE[how]].forEach((row, y) => [...row].forEach((k, x) => { if (HUE[k]) { const page = c.getContext("2d"); page.fillStyle = HUE[k]; page.fillRect(x * dots, y * dots, dots, dots); } }));
  };
  // the map in small: the trunk grows to the right as far as the tip, branches leave it and end in a node. [leaves the trunk at, up or down, ends at]
  const TREE = [[4, -1, 21], [15, 1, 44], [30, -1, 56]], buds = [];
  const box = (into, x, y, w, h, hue) => { into.insertAdjacentHTML("beforeend", `<i data-part="box" style="left:${x * U}px;top:${y * U}px;width:${w * U}px;height:${h * U}px;background:${hue}"></i>`); return into.lastElementChild; };
  $("tree").innerHTML = `<div data-part="clip" data-k="grown" style="left:0;top:0;height:${13 * U}px"></div>`;
  for (const [x, d, end] of TREE) {
    box($("grown"), x + 5, 6 + 4 * d, end - x - 5, 1, "#2a7f8c");
    for (const i of [1, 2, 3, 4]) buds.push([x + i, box($("tree"), x + i, 6 + d * i, 1, 1, "#2a7f8c")]);
    buds.push([end, box($("tree"), end, d < 0 ? 1 : 10, 2, 2, HUE.b)]);
  }
  box($("grown"), 0, 6, 64, 1, HUE.l);
  // where the text ends after every letter
  const letters = $("text").firstChild, ruler = document.createRange(), wide = [...TASK].map((_, i) => { ruler.setStart(letters, 0); ruler.setEnd(letters, i + 1); return ruler.getBoundingClientRect().width / (root.currentCSSZoom || 1); });
  const time = s => { const n = Math.round(mix(1, 134, ease((s - FIRST) / (DONE - FIRST)))); return n < 60 ? n + "s" : Math.floor(n / 60) + "m " + n % 60 + "s"; };

  return t => {
    const s = t < HOLD ? 99 : t - HOLD, gone = s < .3, writes = !gone && s < SENT, runs = !gone && s >= SENT && s < DONE, empty = s > .2 && s < SENT + .3;
    const p = at => gone ? 1 - ease(s / .25) : ease((s - at) / .3), from = gone ? 99 : s;
    // the window is as tall as its conversation: its top stays, it grows once when the run has ended
    const tall = mix(low, high, s < 1 ? 1 - ease(s / .4) : ease((s - DONE) / .45));
    for (const id of ["app", "view"]) $(id).style.height = tall.toFixed(2) + "px"; $("ring").style.height = (tall + 2).toFixed(2) + "px"; move("shade", 0, tall - high);
    // a new chat: the question in the middle with the input under it, which goes to the bottom when the task is sent
    const fresh = s < 90 ? ease((s - .05) / .35) * (1 - ease((s - SENT) / .4)) : 0; clear("what", clamp(fresh * 2 - 1)); move("ask", 0, tall - high - lift * fresh);
    put("name", empty ? "New chat" : "Add rate limiting"); clear("project", empty ? 0 : 1);
    show("me", p(SENT + .1)); show("took", p(FIRST - .15), 0); show("first", p(FIRST)); show("says", p(DONE)); show("last", p(DONE + .1));
    clear("worked", runs ? 0 : 1); clear("working", runs ? 1 : 0); if (runs) put("time", time(s));
    const n = writes ? Math.round(clamp((s - .45) / 1) * TASK.length) : 0, end = n ? wide[n - 1] : 0;
    $("typed").style.width = end.toFixed(2) + "px"; clear("typed", n ? 1 : 0); clear("caret", n ? 1 : 0); move("caret", end, 0);
    clear("hint", n ? 0 : 1); put("hint", writes ? "Ask Codex anything" : "Ask for follow-up changes");
    const [name, face] = GO[n ? "send" : runs ? "stop" : "idle"]; $("go").className = name; put("go", face); $("go").style.transform = `scale(${s > SENT - .12 && s < SENT + .1 ? .88 : 1})`;
    // the first card: the tree grows while he types, then its button steps back
    const tip = Math.round((gone ? 1 : ease((s - FIRST - .1) / 1.9)) * 64), rests = gone ? 1 : ease((s - DONE) / .35);
    $("grown").style.width = tip * U + "px"; for (const [at, e] of buds) e.style.opacity = tip >= at ? 1 : 0; move("work", (tip - 64) * U, 0);
    pose("work", from > FIRST && from < DONE && Math.floor(s * 6) % 2 ? "right" : "left"); clear("tree", 1 - rests * .28); clear("solid", 1 - rests); clear("thin", rests);
    // the last card: its steps rise, the mascot lands on the middle one, the switch is pressed, he jumps on
    steps.forEach((h, i) => { const up = ease((from - DONE - .25 - i * .14) / .5); move("s" + i, 0, h * (1 - up)); clear("n" + i, clamp(up * 2)); });
    const on = ease((from - PRESS) / .16), leap = clamp((from - PRESS - .15) / .5), land = clamp((from - DONE - .75) / .22), whole = v => Math.round(v / U) * U;
    move("knob", (on - 1) * $("knob").offsetWidth, 0); $("switch").style.background = on > .5 ? "#0c6573" : "#4a5a5e"; clear("fill", .16 + .84 * on); clear("calm", on); $("s2").style.color = on > .5 ? "#0a2328" : "#86e6ef";
    pose("man", "stands"); clear("man", land > 0 ? 1 : 0); if (leap === 1) move("man", ...hop); else move("man", whole(leap * hop[0]), whole(leap * hop[1] - Math.sin(leap * Math.PI) * 4 * U - (1 - land) * 5 * U));
    // the pointer
    const go = ease((s - PRESS + .75) / .65), off = ease((s - PRESS - .3) / .55), [a, b, c] = hand, way = i => mix(mix(a[i], b[i], go), c[i], off);
    clear("pointer", s < 1 ? 0 : ease((s - PRESS + .8) / .2) * (1 - ease((s - PRESS - .45) / .35))); move("pointer", way(0), way(1), ` scale(${s > PRESS - .08 && s < PRESS + .14 ? .86 : 1})`);
  };
};
