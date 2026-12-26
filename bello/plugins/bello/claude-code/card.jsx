// All that is drawn: the line and the card. Both take the run as run.js gives it and the elements of the surface.
import { cellsOf, manOf, svgOf, trackOf } from './mascot.js'

const PLAIN_BELOW = 59 // in fewer columns than this the card is text alone
const MOST = 96 // columns of the card
const STEP = 24 // columns of a step
const STAIRS = 9 // rows of the steps, with the prices and the mascot on them
const LEAST = 6 // rows of a picture: the line has just these, the steps make do with them
const MAN = 9 // columns of the mascot
const MOST_ROWS = 3 // of a text
const NO_RUN = 'No Bello run to show in this project.'

// The colours of the card in the Codex app: those of the mascot under the letters of his pixels, and each step's own
// with the one of its words. Where the background cannot be told, the ones that are seen on any. A Raster has only 4096
// colours: the step he stands on has one of them, or the ground under his feet would be another one.
const DARK = {
  dim: { color: '#7d858b' }, saved: { color: '#86ddae' }, branch: '#2a7f8c',
  b: '#88eeee', l: '#3ec2d2', e: '#0a2328', t: '#8b969d', v: '#5b666d', w: '#e8fcff',
  was: ['#2b3036', '#ececec'], full: ['#88eeee', '#0a2328'], calm: ['#5ac8d4', '#0a2328'], next: ['#223335', '#86e6ef'],
}
const LOOKS = {
  dark: DARK,
  light: {
    dim: { color: '#6b7378' }, saved: { color: '#1a7f4b' }, branch: '#a9dde3',
    b: '#6fd9e4', l: '#2fb0c1', e: '#0a2328', t: '#8f9ba2', v: '#66727a', w: '#e8fcff',
    was: ['#e6eaec', '#1d2123'], full: ['#88eeee', '#0a2328'], calm: ['#b4edf3', '#0a2328'], next: ['#e0f5f8', '#0b7684'],
  },
  unknown: { ...DARK, dim: { dimColor: true }, saved: { color: 'success' }, b: '#6fd9e4', l: '#2fb0c1' },
}

const lengthOf = parts => parts.reduce((sum, part) => sum + part.text.length, 0)
const textOf = parts => parts.map(part => part.text).join('')

/** A row of parts, each with a `text` and how it looks: `dim`, `saved`, `bold`. */
function spans(parts, look, { Text }) {
  return parts.map(({ text, dim, saved, bold }) => (
    <Text {...(dim ? look.dim : saved ? look.saved : {})} {...(bold ? { bold: true } : {})}>{text}</Text>
  ))
}

/** Breaks a text into rows of at most `width`, between words. */
function wrap(text, width) {
  const rows = ['']
  for (const word of text.split(' ')) {
    const row = rows.at(-1)
    if (row && row.length + 1 + word.length > width) rows.push(word)
    else rows[rows.length - 1] = row ? `${row} ${word}` : word
  }
  if (rows.length <= MOST_ROWS) return rows
  const last = rows[MOST_ROWS - 1]
  return [...rows.slice(0, MOST_ROWS - 1), `${last.length + 2 > width ? last.slice(0, last.lastIndexOf(' ')) : last} …`]
}

// ---- the line

/** The line in parts: as much of it as fits in `columns`, the least important left out first. */
export function lineOf(run, columns) {
  const took = run.seconds < 60 ? 'less than a minute' : run.time
  const name = [{ text: 'bello', bold: true }]
  const door = [{ text: ' /bello', dim: true }]
  const saved = run.saving && ['running', 'done'].includes(run.state) ? [{ text: `saved ${run.saving.percent}%`, saved: true }] : []
  let choices
  if (run.state === 'running') {
    const stages = run.stages.map(({ name, isNow }) => (isNow ? { text: `${name} ●` } : { text: `${name} ✓`, dim: true }))
    const now = stages.filter(stage => !stage.dim)
    const time = [{ text: run.time, dim: true }]
    choices = [
      [...name, ...stages, ...time, ...saved, ...door], [...name, ...stages, ...time, ...saved], [...name, ...now, ...time, ...saved],
      [...now, ...time, ...saved], [...now, ...time], now,
    ]
  } else {
    const end = [{ text: run.state === 'done' ? `done in ${took}` : `${run.state} after ${took}`, dim: run.state === 'done' }]
    choices = [[...name, ...end, ...saved, ...door], [...name, ...end, ...saved], [...name, ...end], end]
  }
  const rows = choices.map(parts => parts.map((part, i) => (i ? { ...part, text: `  ${part.text}` } : part)))
  return rows.find(parts => lengthOf(parts) <= columns) ?? []
}

/** The line under the prompt. */
export function lineRow(run, columns, look, elements) {
  return <elements.Text wrap="truncate-end">{spans(lineOf(run, columns), LOOKS[look], elements)}</elements.Text>
}

/** The same line where it can be pressed. */
export function lineButton(run, columns, look, elements, onPress) {
  const parts = lineOf(run, columns)
  return <elements.Button key="line" label={textOf(parts)} plain onPress={onPress}>{spans(parts, LOOKS[look], elements)}</elements.Button>
}

// ---- the card

/** What there is to say as plain text: how a run is going and what it saves, or the summary of one that has ended. */
export function linesOf(run) {
  if (!run) return [NO_RUN]
  return run.state === 'running' ? [run.line, ...pricesOf(run)] : run.summary
}

/** The price of a step in parts, the unit once: only the next run's is an estimate. */
const priceOf = ({ name, amount, unit }, i) => [
  { text: name === 'next run' ? 'about ' : '', dim: true }, { text: amount, bold: true }, { text: !i && unit === 'tokens' ? ' tokens' : '', dim: true },
]

/** The prices in words: the steps of a run that is done, or the saving so far. */
function pricesOf({ state, steps, saving }) {
  if (steps.length) return [steps.map((step, i) => `${step.name} ${textOf(priceOf(step, i))}`).join(', ')]
  return saving && state === 'running' ? [`this run ${saving.spent}, ${saving.against} ${saving.without}  (${saving.unit})`] : []
}

/** The saver's price in quality, which nobody turns it on without; once it is on, that it is. */
const saverText = ({ isOn, label, does, price }) => (isOn ? `${label} on from the next run.` : `${does}: ${price}`)

/** What can be done, in as many rows as it takes. */
function actions(run, width, { Box, Button }, act) {
  const saver = run?.saver
  const all = [ // each with its width
    ['[ Open the map ]'.length, <Button key="map" label="Open the map" onPress={act.openMap} />],
    ['[ Close ]'.length, <Button key="close" role="dismiss" label="Close" dimColor onPress={act.toggle} />],
  ].slice(run ? 0 : 1)
  if (saver) {
    const label = saver.isOn ? 'Turn it off' : 'Turn it on'
    const length = `[ ${label} ]`.length
    // While it is saved the same button stands there, as wide as before: without it the next Enter would press its neighbour.
    all.unshift([length, saver.isSaving
      ? <Button key="saver" label={'saving'.padEnd(length)} plain dimColor onPress={() => {}} />
      : <Button key="saver" label={label} onPress={() => act.turnSaver(!saver.isOn)} />])
  }
  const rows = [[]]
  let used = 0
  for (const [length, element] of all) {
    if (used && used + 2 + length > width) {
      rows.push([])
      used = 0
    }
    rows.at(-1).push(element)
    used += (used ? 2 : 0) + length
  }
  return rows.map(row => <Box flexDirection="row" gap={2}>{row}</Box>)
}

/** The mascot at his laptop, for a `Raster` beside the line. */
export const typing = (pose, look) => cellsOf(manOf(pose, LOOKS[look], 0, 2), MAN, LEAST)

/** The line of a run that goes on, with the mascot at its end. */
function track(run, columns, look, pose, { Box, Raster, Svg }) {
  const { tip, trunk, branches, nodes } = trackOf(run, columns)
  const { l, branch, b } = LOOKS[look]
  const boxes = [[trunk, l], [branches, branch], [nodes, b]]
    .flatMap(([all, colour]) => all.map(([x, y, ...size]) => [x, y - 1, ...size, colour])) // its uppermost pixels are empty
  if (!Raster) return <Svg source={svgOf([...boxes, ...manOf(pose, LOOKS[look], tip, 2)], tip + MAN, LEAST)} alt={run.said} />
  return (
    <Box flexDirection="row">
      <Raster key="line" columns={tip} rows={LEAST} cells={cellsOf(boxes, tip, LEAST)} />
      <Raster key="mascot" columns={MAN} rows={LEAST} cells={typing(pose, look)} />
    </Box>
  )
}

/** The mascot alone; the lowest half row can be the `ground` he stands on. */
function mascot(pose, look, { Raster, Svg }, ground) {
  const boxes = [...manOf(pose, look, 0, ground ? 0 : 1), ...(ground ? [[0, 7, MAN + 1, 1, ground]] : [])]
  return Raster
    ? <Raster key="mascot" columns={MAN + 1} rows={4} cells={cellsOf(boxes, MAN + 1, 4)} />
    : <Svg source={svgOf(boxes, MAN + 1, 4)} alt="Bello's mascot" />
}

/** The prices of a run that is done as steps at their true heights, `rows` in all, and the mascot on the one that counts. */
function stairs({ steps, saver }, columns, rows, look, elements) {
  const { Box, Text, Raster } = elements
  const width = Math.min(STEP, Math.floor((columns + 1) / steps.length) - 1)
  const now = steps.findIndex(step => step.name === 'this run')
  const at = saver?.isOn ? steps.length - 1 : now
  const tall = Math.min(rows - 1, (rows - 3.5) / steps[now].share) // the dearest, with room for him on this run
  return (
    <Box flexDirection="row" gap={1}>
      {steps.map((step, i) => {
        const { name, share } = step
        const [colour, ink] = look[{ 'without Bello': 'was', 'this run': saver?.isOn ? 'calm' : 'full', 'next run': saver?.isOn ? 'full' : 'next' }[name]]
        const high = Raster ? Math.max(1, Math.round(tall * share * 2)) / 2 : tall * share // a cell has two halves
        const half = Raster && high % 1 ? colour : undefined
        const price = priceOf(step, i).slice(width < STEP ? 1 : 0)
        const side = i === at && lengthOf(price) + 2 + MAN < width ? MAN + 1 : 0
        return (
          <Box flexDirection="column" justifyContent="flex-end" width={width} height={rows}>
            <Box flexDirection="row">
              <Box flexDirection="column" justifyContent="flex-end" width={width - side}>
                <Text wrap="truncate-end"> {spans(price, look, elements)}</Text>
                {high < 1 ? <Text {...look.dim}> {name}</Text> : ''}
                {half ? <Text color={colour}>{'▄'.repeat(width - side)}</Text> : ''}
              </Box>
              {side ? mascot('stand', look, elements, half) : ''}
            </Box>
            {high < 1 ? '' : (
              <Box width={width} height={Raster ? Math.floor(high) : high} paddingTop={half || high < 2 ? 0 : 1} backgroundColor={colour}>
                <Text color={ink}> {name}</Text>
              </Box>
            )}
          </Box>
        )
      })}
    </Box>
  )
}

/**
 * The open card: a picture, a quiet line and the buttons. With less room for it the mascot stands beside the words, and
 * where there is next to none, or a screen reader, there are only words. `space` has `columns`, `rows`, whether it is a
 * terminal, `hasCells`, and whether it `isRead` aloud. The run's saver also has whether it is saved as on, `isOn`, and what
 * a press does: `isSaving`, or the `refusal`. `act` has what the buttons do.
 * Gives back the tree, how many rows it takes and whether the mascot types in it.
 */
export function card(run, space, look, pose, table, act) {
  const elements = space.hasCells ? table : { ...table, Raster: undefined } // elsewhere there is one too, but it draws nothing
  const { Box, Text } = elements
  const { state, said, steps = [], saver } = run ?? { said: NO_RUN }
  const isLine = state === 'running'
  const isDrawn = said && !space.isRead && space.columns >= PLAIN_BELOW
  const columns = Math.min(space.columns, MOST)
  const quiet = [saver ? saverText(saver) : said, saver?.refusal ? `Not saved: ${saver.refusal}.` : ''].filter(Boolean)
  const wordsAndButtons = (lines, width, how) => [
    ...lines.flatMap(line => wrap(line, width)).map(row => <Text wrap="truncate-end" {...how}>{row}</Text>),
    ...actions(run, width, elements, act),
  ]
  if (isDrawn && (isLine || steps.length)) {
    const beneath = wordsAndButtons(quiet, columns, LOOKS[look].dim)
    const room = space.rows - beneath.length
    const rows = isLine || steps.length < 2 ? LEAST : Math.max(LEAST, Math.min(STAIRS, room - 1))
    if (rows <= room) {
      const picture = isLine ? track(run, columns, look, pose, elements) : stairs(run, columns, rows, LOOKS[look], elements)
      const gap = rows < room ? [<Text> </Text>] : []
      const tree = <Box flexDirection="column">{[picture, ...gap, ...beneath]}</Box>
      return { tree, height: rows + gap.length + beneath.length, isTyping: isLine && run.doing !== 'paused' }
    }
  }
  const lines = said
    ? [said, ...(run ? pricesOf(run) : []), ...(saver ? quiet : [])]
    : linesOf(run).map(line => line.replace(/ *█+ */, '  ')).filter(Boolean) // the summary of an older Bello
  const rows = wordsAndButtons(lines, isDrawn ? columns - MAN - 3 : space.columns)
  const words = <Box flexDirection="column">{rows}</Box>
  if (!isDrawn) return { tree: words, height: rows.length }
  const tree = <Box flexDirection="row" alignItems="center" gap={2}>{mascot(isLine ? pose : 'stand', LOOKS[look], elements)}{words}</Box>
  return { tree, height: Math.max(4, rows.length) }
}
