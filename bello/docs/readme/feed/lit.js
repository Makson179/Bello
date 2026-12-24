// Fill every lit panel (.panel) with its long-exposure streaks and grain, seeded so renders repeat.
for (const panel of document.querySelectorAll(".panel")) {
  const W = panel.offsetWidth, H = panel.offsetHeight, NS = "http://www.w3.org/2000/svg";
  let seed = +(panel.dataset.seed || 11); const rnd = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
  const svg = document.createElementNS(NS, "svg"); svg.setAttribute("class", "streaks"); svg.setAttribute("width", W); svg.setAttribute("height", H);
  const cols = ["255,194,133", "255,122,23", "214,84,120", "196,181,253", "160,195,236"];
  for (let i = 0; i < 70; i++) {
    const y = 30 + rnd() * (H - 30), x0 = -60 + rnd() * (W - 60), len = 160 + rnd() * 520, bend = -30 + rnd() * 60;
    const p = document.createElementNS(NS, "path");
    p.setAttribute("d", `M${x0.toFixed(1)} ${y.toFixed(1)} q ${len / 2} ${(bend - 40 * (1 - y / H)).toFixed(1)} ${len} ${(-8 - rnd() * 30).toFixed(1)}`);
    p.setAttribute("fill", "none");
    p.setAttribute("stroke", `rgba(${cols[Math.floor(rnd() * cols.length)]},${(0.08 + rnd() * 0.26).toFixed(2)})`);
    p.setAttribute("stroke-width", (0.6 + rnd() * 2.2).toFixed(1));
    p.setAttribute("stroke-linecap", "round");
    svg.appendChild(p);
  }
  panel.appendChild(svg);
  const grain = document.createElementNS(NS, "svg"); grain.setAttribute("class", "grain"); grain.setAttribute("width", W); grain.setAttribute("height", H);
  grain.innerHTML = `<filter id="n${seed}"><feTurbulence type="fractalNoise" baseFrequency=".9" numOctaves="2" seed="3"/><feColorMatrix values="0 0 0 0 .5  0 0 0 0 .5  0 0 0 0 .5  0 0 0 .55 0"/></filter><rect width="${W}" height="${H}" filter="url(#n${seed})"/>`;
  panel.appendChild(grain);
}
