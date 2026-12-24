// Bello's mascot, the one of the README, pixel by pixel. Two pixels, one above the other, fill one cell of a terminal.
const MASK = ['...xxx.xxx...', '.xxxxx.xxxxx.', '.xxxxxxxxxxx.', ...Array(6).fill('xxxxxxxxxxxxx'), '.xxxxxxxxxxx.']
const COLUMNS = 23
const PIXEL_ROWS = 20
const [LEFT, TOP] = [5, 6] // where the body's own pixels start
export const SIZE = { columns: COLUMNS, rows: PIXEL_ROWS / 2 }

const isBody = (x, y) => MASK[y]?.[x] === 'x'
const mirror = pixels => pixels.map(([x, y]) => [12 - x, y])
const rect = (left, top, width, height) =>
  Array.from({ length: width * height }, (_, i) => [left + (i % width), top + Math.floor(i / width)])
const hand = (x, y) => rect(x, y, 3, 3).filter(([column, row]) => column !== x + 1 || row !== y + 1)

const EYES = {
  open: [...rect(2, 4, 3, 3), ...rect(8, 4, 3, 3)],
  side: [...rect(3, 4, 3, 3), ...rect(9, 4, 3, 3)],
  down: [...rect(2, 5, 3, 3), ...rect(8, 5, 3, 3)],
  shut: [...rect(2, 6, 3, 1), ...rect(8, 6, 3, 1)],
  glad: [[2, 6], [3, 5], [4, 6], [8, 6], [9, 5], [10, 6]],
}
const ARM = {
  down: [[-1, 5], [-2, 6], ...hand(-4, 7)],
  up: [[-1, 3], [-2, 2], ...hand(-4, -1)],
  rest: [[-1, 6], ...hand(-3, 7)],
}
const LEGS = [...rect(3, 10, 2, 3), ...rect(8, 10, 2, 3)]
const FEET = [...rect(2, 10, 3, 1), ...rect(8, 10, 3, 1)]

// A pose is a list of [pixels, colour, pixels further down]; the colours are the letters of LOOKS.
function body(eyes, down = 0) {
  const inside = { light: [], middle: [], dark: [] }
  for (const [x, y] of rect(0, 0, 13, 10).filter(([x, y]) => isBody(x, y))) {
    const isLit = !isBody(x, y - 1) || !isBody(x - 1, y)
    const isShaded = !isBody(x, y + 1) || !isBody(x + 1, y)
    inside[x === 6 && y <= 3 ? 'dark' : isLit ? 'light' : isShaded ? 'dark' : 'middle'].push([x, y])
  }
  return [[inside.light, 'a', down], [inside.middle, 'b', down], [inside.dark, 'c', down], [EYES[eyes], 'e', down]]
}
const standing = (eyes, arm) => [...body(eyes), [LEGS, 'c'], [ARM[arm], 'w'], [mirror(ARM[arm]), 'w']]
const typing = (eyes, isLeft) => [
  ...body(eyes, 1),
  [rect(1, 8, 11, 1), 't'], [rect(1, 9, 11, 4), 's'], [rect(6, 10, 1, 2), 'a'], [rect(0, 13, 13, 1), 'v'],
  [rect(-2, isLeft ? 11 : 12, 2, 2), 'w'], [rect(13, isLeft ? 12 : 11, 2, 2), 'w'],
]
const SPARKS = [[2, -4], [3, -3], [6, -5], [6, -4], [10, -4], [9, -3]]
const POSES = {
  stand: standing('open', 'down'),
  blink: standing('shut', 'down'),
  glad: [...standing('glad', 'up'), [SPARKS, 'l']],
  type0: typing('down', false),
  type1: typing('down', true),
  typeBlink: typing('shut', false),
  look: [ // through a magnifying glass
    ...body('side', 2), [FEET, 'c', 2], [ARM.rest, 'w', 2], [[[13, 6], [14, 5], [14, 4]], 'w', 2],
    [[[15, 0], [16, 0], [14, 1], [17, 1], [14, 2], [17, 2], [15, 3], [16, 3]], 'g', 2], [rect(15, 1, 2, 2), 'q', 2],
  ],
}

/** Its colours. On a light background the light ones are darker; where the background is unknown it gets a dark edge. */
const DARK = { a: 0xd2fafd, b: 0x86e6ef, c: 0x3ec2d2, e: 0x0a2328, w: 0xa9eef4, l: 0xcff6fa, g: 0xe8fdff, q: 0x7a9197, t: 0x93a0a8, s: 0x5e6a72, v: 0x3c454b }
const LOOKS = {
  dark: DARK,
  light: { ...DARK, a: 0x5fcfdc, b: 0x3bb5c5, c: 0x1f8fa0, w: 0x3bb5c5, l: 0x3bb5c5, g: 0x1f8fa0, q: 0xcfe3e7 },
  unknown: { ...DARK, edge: 0x0a2328 },
}

/** Pictures a second. */
export const PACE = 6
/** The pose for a moment, `tick` pictures after the card was opened or the run ended. */
export function poseAt(state, tick, isStill) {
  if (state === 'running') {
    if (isStill) return 'type0'
    return tick % 84 >= 60 ? 'look' : tick % 31 === 30 ? 'typeBlink' : `type${tick % 2}`
  }
  if (state === 'done' && !isStill && tick < 1.6 * PACE) return tick % 3 === 0 ? 'gladUp' : 'glad'
  return !isStill && tick % 22 === 21 ? 'blink' : 'stand'
}

/** The colour of each pixel, row by row; undefined where there is none. */
function pixelsOf(pose, look) {
  const pixels = Array(COLUMNS * PIXEL_ROWS).fill(undefined)
  const up = pose === 'gladUp' || pose.startsWith('type') ? 1 : 0
  for (const [spots, colour, down = 0] of POSES[pose === 'gladUp' ? 'glad' : pose]) {
    for (const [x, y] of spots) pixels[(TOP + y + down - up) * COLUMNS + LEFT + x] = LOOKS[look][colour]
  }
  const { edge } = LOOKS[look]
  if (edge === undefined) return pixels
  const isNextTo = i => (i % COLUMNS && pixels[i - 1]) || ((i + 1) % COLUMNS && pixels[i + 1]) || pixels[i - COLUMNS] || pixels[i + COLUMNS]
  return pixels.map((colour, i) => colour ?? (isNextTo(i) ? edge : undefined))
}

/** The picture for a `Raster` of the last `rows` rows. */
export function cellsOf(pose, look, rows = SIZE.rows) {
  const NONE = 0x01000000
  const pixels = pixelsOf(pose, look).slice(-rows * 2 * COLUMNS)
  const words = []
  for (let row = 0; row < rows; row++) {
    for (let x = 0; x < COLUMNS; x++) {
      const upper = pixels[row * 2 * COLUMNS + x]
      const lower = pixels[(row * 2 + 1) * COLUMNS + x]
      if (upper === undefined) words.push(lower === undefined ? 0x20 : 0x2584, lower ?? NONE, NONE) // ▄
      else words.push(upper === lower ? 0x2588 : 0x2580, upper, lower ?? NONE) // █ ▀
    }
  }
  return new Uint8Array(Uint32Array.from(words).buffer).toBase64()
}

/** The same picture for a surface that draws no cells. */
export function svgOf(pose, look) {
  const dots = pixelsOf(pose, look).flatMap((colour, i) =>
    colour === undefined ? [] : `<path fill="#${colour.toString(16).padStart(6, '0')}" d="M${i % COLUMNS} ${Math.floor(i / COLUMNS)}h1v1h-1z"/>`)
  return `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${COLUMNS} ${PIXEL_ROWS}" shape-rendering="crispEdges">${dots.join('')}</svg>`
}
