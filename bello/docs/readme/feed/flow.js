// One light under the whole README. The cards stand edge to edge with no gap, and each draws its own slice of the same
// glows, so the light of one section goes on in the next and no card ends in a line.
//   <script src="flow.js" data-card="roles"></script>            the glows become the card's lowest layer
//   ... data-after="#ground"                                     or the layer right above that element
//   ... data-height="2002"                                       a page for phones, laid out anew: as wide as all, but as high as it says
// A card's height is written here once: change it here and in the card's <meta name="shot">, then draw its neighbours again.
(() => {
  const CARDS = [["hero", 740], ["sponsors", 322], ["agents", 234], ["stargazers", 438], ["install", 690], ["roles", 524],
                 ["features", 1086], ["saved", 934], ["runmap", 604], ["ask", 728], ["sunrise", 576], ["table", 740]];
  const VIOLET = "124,58,237", ROSE = "214,84,120", AMBER = "255,122,23", SKY = "102,148,253", TEAL = "52,213,154", SILVER = "150,165,220";
  // [the card above the seam, x, how far below the seam, half width, half height, colour, strength]
  const LIGHTS = [
    ["hero", 419, 66, 470, 130, VIOLET, .18],
    ["sponsors", 215, 4, 300, 120, SKY, .17], ["sponsors", 625, 4, 300, 120, TEAL, .12],
    ["agents", 419, 20, 440, 170, VIOLET, .20], ["agents", 250, 0, 240, 90, SKY, .07],
    ["stargazers", 170, 10, 330, 180, VIOLET, .30], ["stargazers", 640, 0, 340, 170, SKY, .17], ["stargazers", 430, 10, 260, 110, ROSE, .12],
    ["install", 560, -20, 400, 170, AMBER, .17], ["install", 300, 0, 420, 190, ROSE, .15], ["install", 150, -10, 300, 180, VIOLET, .22],
    ["roles", 200, 0, 360, 170, SILVER, .16], ["roles", 600, 10, 380, 150, VIOLET, .12],
    ["features", 640, 0, 340, 150, SILVER, .13], ["features", 190, 20, 340, 170, AMBER, .13], ["features", 330, 0, 400, 180, ROSE, .12],
    ["saved", 640, 0, 340, 150, SILVER, .13], ["saved", 190, 20, 340, 170, AMBER, .13], ["saved", 330, 0, 400, 180, ROSE, .12],
    ["runmap", 190, -10, 340, 190, VIOLET, .30], ["runmap", 600, 0, 360, 170, AMBER, .15], ["runmap", 430, 0, 420, 160, ROSE, .13],
    ["ask", 220, 0, 360, 190, VIOLET, .30], ["ask", 640, 0, 340, 170, AMBER, .16], ["ask", 430, 0, 420, 160, ROSE, .12],
    ["sunrise", 620, 34, 380, 170, VIOLET, .24], ["sunrise", 220, 40, 340, 160, ROSE, .13],
    ["table", 419, -20, 420, 60, VIOLET, 0],
  ];
  const script = document.currentScript, me = script.dataset.card, top = {}, end = {}; let y = 0;
  if (script.dataset.height) CARDS.find(([name]) => name === me)[1] = +script.dataset.height;
  for (const [name, h] of CARDS) { top[name] = y; y += h; end[name] = y; }
  const height = end[me] - top[me], N = 10;
  const shot = +document.querySelector('meta[name="shot"]').content.split("x")[1];
  if (shot !== height) throw new Error(`flow.js: ${me} is ${height} px here and ${shot} px in its page`);
  const glow = ([after, x, dy, rx, ry, rgb, a]) => {
    const stops = Array.from({ length: N + 1 }, (_, k) => `rgba(${rgb},${(a * (.5 + .5 * Math.cos(Math.PI * k / N)) ** 1.2).toFixed(4)}) ${100 * k / N}%`);
    return `radial-gradient(ellipse ${rx}px ${ry}px at ${x}px ${end[after] + dy - top[me]}px, ${stops.join(", ")})`;
  };
  const near = LIGHTS.filter(([after, , dy, , ry]) => Math.abs(end[after] + dy - (top[me] + height / 2)) < ry + height / 2);
  const layer = document.createElement("div"), sides = "linear-gradient(90deg, transparent 0, rgba(0,0,0,.5) 34px, #000 90px, #000 748px, rgba(0,0,0,.5) 804px, transparent 838px)";
  layer.id = "flow"; layer.setAttribute("aria-hidden", "true");
  layer.style.cssText = `position:absolute;left:0;top:0;width:838px;height:${height}px;pointer-events:none;background:${near.map(glow).join(", ") || "none"};-webkit-mask-image:${sides};mask-image:${sides}`;
  const after = script.dataset.after && document.querySelector(script.dataset.after);
  if (after) after.after(layer); else document.querySelector(".s, main").prepend(layer);
})();
