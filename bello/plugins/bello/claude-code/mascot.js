// Bello's mascot and the line of a run, pixel by pixel: the same as on the card in the Codex app (supervisor/run_card.html).
const MAN = {
  stand: ['..bb.bb..', '.bbbbbbb.', '.beebeeb.', '.beebeeb.', 'lbbbbbbbl', '.bbbbbbb.', '..l...l..'],
  type0: ['..bb.bb..', '.bbbbbbb.', '.beebeeb.', '.beebeeb.', '.ttttttt.', 'ltttwttt.', 'vvvvvvvvl'],
  type1: ['..bb.bb..', '.bbbbbbb.', '.beebeeb.', '.beebeeb.', '.ttttttt.', '.tttwtttl', 'lvvvvvvvv'],
}
const LEAD = 4, LEAST = 6 // pixels before the first branch, and of each one
const AHEAD = 600 // seconds of room before a run that goes on
const REST = 4 // pixels between the last branch of a run that is over and the mascot
/** The line of a run in `columns` x 13 pixels, as boxes [x, y, width, height]: the time from left to right, and a branch for
 *  every stage it had, up for work and down for checks. The mascot stands at the `tip`. */
export function trackOf({ stretches, seconds, isOver }, columns) {
  const room = columns - 9, spare = LEAD + (isOver ? REST : 0)
  const seen = stretches.slice(-Math.max(1, Math.floor((room - spare) / LEAST))), least = spare + LEAST * seen.length
  const tip = Math.max(least, Math.round(isOver ? room : (room * seconds) / (seconds + AHEAD)))
  const at = (i) => Math.round(LEAD + LEAST * i + (tip - least) * (i < seen.length ? seen[i].since / (seconds || 1) : 1))
  const branches = [], nodes = []
  seen.forEach(({ name }, i) => {
    const from = at(i), end = at(i + 1), down = /^(review|adversary)/.test(name) ? 1 : -1
    for (let step = 1; step < 5; step++) branches.push([from + step, 6 + down * step, 1, 1])
    branches.push([from + 5, 6 + down * 4, end - from - 5, 1])
    if (end < tip) nodes.push([end, down < 0 ? 1 : 10, 2, 2])
  })
  return { tip, trunk: [[0, 6, tip, 1]], branches, nodes }
}

/** The mascot in a pose, his upper left pixel at [left, top]: boxes with their colours. */
export const manOf = (pose, look, left, top) =>
  MAN[pose].flatMap((row, y) => [...row].flatMap((kind, x) => (kind === '.' ? [] : [[left + x, top + y, 1, 1, look[kind]]])))

/** Boxes [x, y, width, height, colour] as the cells of a `Raster`: two pixels, one above the other, fill one. */
export function cellsOf(boxes, columns, rows) {
  const NONE = 0x01000000
  const pixels = Array(columns * rows * 2).fill(NONE)
  for (const [x, y, width, height, colour] of boxes) {
    for (let row = y; row < y + height; row++) pixels.fill(parseInt(colour.slice(1), 16), row * columns + x, row * columns + x + width)
  }
  const cells = Array.from({ length: columns * rows }, (_, i) => {
    const at = i + Math.floor(i / columns) * columns
    const [upper, lower] = [pixels[at], pixels[at + columns]]
    return upper !== NONE ? [0x2580, upper, lower] : lower !== NONE ? [0x2584, lower, NONE] : [0x20, NONE, NONE] // ▀ ▄
  })
  return new Uint8Array(Uint32Array.from(cells.flat()).buffer).toBase64()
}

/** The same boxes for a surface that draws no cells. */
export function svgOf(boxes, columns, rows) {
  const drawn = boxes.map(([x, y, width, height, colour]) => `<path fill="${colour}" d="M${x} ${y}h${width}v${height}h-${width}z"/>`)
  return `<svg xmlns="http://www.w3.org/2000/svg" width="${columns * 8}" height="${rows * 16}" viewBox="0 0 ${columns} ${rows * 2}" shape-rendering="crispEdges">${drawn.join('')}</svg>`
}
