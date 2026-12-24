// All that is drawn: the line and the card. Both take the run as run.js gives it and the elements of the surface.
import { cellsOf, SIZE, svgOf } from './mascot.js'

const FACTS = 63 // columns of the facts, and of the bar beneath them
const LABEL = 9
const MASCOT = SIZE.columns + 2 + 5 // with the room left and right of it
const PLAIN_BELOW = 64 // in a terminal narrower than this there are only plain lines
const MOST_ROWS = 3 // of one fact

// The parts of the bar have to be easy to tell apart and stay one family of colours.
const LOOKS = {
  dark: {
    dim: { color: '#7d858b' }, rule: { color: '#33393d' }, saved: { color: '#86ddae' },
    coder: '#e8fcff', review: '#67d9e8', adversary: '#2c93cb', rest: '#34506b',
  },
  light: {
    dim: { color: '#6b7378' }, rule: { color: '#ccd3d6' }, saved: { color: '#1a7f4b' },
    coder: '#0b3b4a', review: '#16879a', adversary: '#5fb4e0', rest: '#b9c6d2',
  },
  // Whether the background is dark cannot be told: colours of the person's theme, and a thin dark edge on the bar.
  unknown: {
    dim: { dimColor: true }, rule: { dimColor: true }, saved: { color: 'success' }, edge: '#0a2328',
    coder: '#e8fcff', review: '#67d9e8', adversary: '#2c93cb', rest: '#34506b',
  },
}

const lengthOf = parts => parts.reduce((sum, part) => sum + part.text.length, 0)
const textOf = parts => parts.map(part => part.text).join('')

/** A row of parts, each with a `text` and how it looks: `dim`, `saved`, `bold`. */
function spans(parts, look, { Text }) {
  return parts.map(({ text, dim, saved, bold }) => (
    <Text {...(dim ? look.dim : saved ? look.saved : {})} {...(bold ? { bold: true } : {})}>{text}</Text>
  ))
}

/** Breaks a row of parts into rows of at most `width`, between words. */
function wrap(parts, width) {
  const rows = [[]]
  for (const { text, ...style } of parts) {
    for (const word of text.split(/(?<! )(?= )/)) {
      const row = rows.at(-1)
      if (row.length && lengthOf(row) + word.length > width) rows.push([{ ...style, text: word.trimStart() }])
      else row.push({ ...style, text: word })
    }
  }
  return rows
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
  if (!run) return ['No Bello run to show in this project.']
  if (run.state !== 'running') return run.summary
  const { saving } = run
  return saving ? [run.line, `this run ${saving.spent}, ${saving.against} ${saving.without}  (${saving.unit})`] : [run.line]
}

/** The rows `label  words`; one with nothing to say is left out. */
function factsOf(run) {
  const { state, saving, saver, stages } = run
  if (state === 'failed' || state === 'stopped') return [['reason', [{ text: run.reason }]]].filter(() => run.reason)
  const isRunning = state === 'running'
  const facts = []
  const add = (label, ...parts) => parts.some(part => part.text) && facts.push([label, parts])
  const saved = () => {
    if (!saving) return
    const unit = saving.unit === 'tokens' ? ' tokens' : ''
    const money = `  ${saving.spent} instead of ${saving.without}${unit}${isRunning ? ' so far' : ''}`
    add('saved', { text: `${saving.percent}%`, saved: true, bold: true }, { text: money })
  }
  if (isRunning) {
    add('now', { text: run.doing })
    add('stages', ...stages.map(({ name, isNow }, i) => ({ text: `${i ? '  ' : ''}${name}\u00a0${isNow ? '●' : '✓'}`, dim: !isNow })))
    saved()
    add('tests', { text: run.tests })
  } else {
    saved()
    add('review', { text: run.checks })
    add('models', { text: run.wrote && `${run.wrote} wrote it` }, { text: run.checked && `${run.wrote && ', '}${run.checked} checked it` })
    if (saver) {
      add('next', { text: `${saver.name} on${saver.isOn ? ' from the next run' : ''}: about ${saver.percent}% less${saver.note ? ',' : ''}` })
      const price = /score was (.+ points lower)/.exec(saver.note)
      add('', { text: price ? `score ${price[1]} in our tests` : saver.note, dim: true })
      add('', { text: saver.refusal && `not saved: ${saver.refusal}` })
    }
  }
  return facts
}

/** How many of `room` cells each share gets: at least one, and all of them together. */
function cellsFor(shares, room) {
  const total = shares.reduce((sum, share) => sum + share, 0)
  const exact = shares.map(share => (share / total) * room)
  const cells = exact.map(length => Math.max(1, Math.floor(length)))
  for (let left = room - cells.reduce((sum, n) => sum + n, 0); left; left -= Math.sign(left)) {
    const wants = cells.map((n, i) => (left > 0 ? exact[i] - n : n > 1 ? n - exact[i] : -Infinity))
    cells[wants.indexOf(Math.max(...wants))] += Math.sign(left)
  }
  return cells
}

function bar(costs, width, look, { Text }) {
  const cells = cellsFor(costs.map(cost => cost.share), width - costs.length + 1)
  const edge = look.edge ? { backgroundColor: look.edge } : {}
  return (
    <Text wrap="truncate-end">
      {costs.flatMap(({ role }, i) => [i ? ' ' : '', <Text color={look[role]} {...edge}>{'▄'.repeat(cells[i])}</Text>])}
    </Text>
  )
}

function legend(costs, width, look, { Text }) {
  const names = costs.map(({ role, amount }) => [role, ` ${role} ${amount}`])
  const choices = [[names, '  '], [names, ' '], [costs.map(({ role }) => [role, ` ${role}`]), '  ']]
  const [entries, gap] = choices.find(([all, gap]) => all.reduce((sum, [, text]) => sum + 1 + text.length + gap.length, -gap.length) <= width) ?? choices[2]
  const edge = look.edge ? { backgroundColor: look.edge } : {}
  return (
    <Text wrap="truncate-end">
      {entries.flatMap(([role, text], i) => [
        i ? gap : '', <Text color={look[role]} {...edge}>■</Text>, <Text {...look.dim}>{text}</Text>,
      ])}
    </Text>
  )
}

/** What can be done, in as many rows as it takes. */
function actions({ state, saver }, width, look, { Box, Text, Button }, act) {
  const all = [ // each with its width
    ['[ Open the map ]'.length, <Button key="map" label="Open the map" onPress={act.openMap} />],
    ['[ Close ]'.length, <Button key="close" role="dismiss" label="Close" dimColor onPress={act.toggle} />],
  ]
  if (saver && state === 'done') {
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

/** The rows of the facts, from the header to the buttons: `width` wide, only the legend may need the whole `room`. */
function column(run, width, room, look, elements, act, { isSpaced, hasBar, hasRule, hasModels, isPadded }) {
  const { Box, Text } = elements
  const words = { running: '  working', done: '  done', failed: '  failed', stopped: '  stopped' }
  const facts = factsOf(run)
    .filter(([label]) => hasModels || label !== 'models')
    .flatMap(([label, parts]) => {
      let rows = wrap(parts, width - LABEL - 2)
      if (label === 'models' && rows.length > 1 && run.wrote && run.checked) { // each half on a row of its own
        rows = [`${parts[0].text},`, parts[1].text.slice(2)].flatMap(text => wrap([{ text }], width - LABEL))
      }
      if (rows.length > MOST_ROWS) rows[MOST_ROWS - 1].push({ text: ' …' })
      return rows.slice(0, MOST_ROWS).map((row, i) => [i ? '' : label, row])
    })
  const empty = () => <Text> </Text>
  const rows = [
    <Box flexDirection="row" justifyContent="space-between" width={width}>
      <Text><Text bold>bello</Text>{spans([{ text: words[run.state], dim: ['running', 'done'].includes(run.state) }], look, elements)}</Text>
      <Text {...look.dim}>{run.time}</Text>
    </Box>,
  ]
  if (hasRule) rows.push(<Text {...look.rule}>{'─'.repeat(width)}</Text>)
  for (const [label, parts] of facts) {
    const row = parts.map(part => ({ ...part, text: part.text.replaceAll('\u00a0', ' ') }))
    rows.push(<Text wrap="truncate-end">{spans([{ text: label.padEnd(LABEL), dim: true }, ...row], look, elements)}</Text>)
  }
  if (isPadded) for (let left = 5 - facts.length; left > 0; left--) rows.push(empty())
  if (hasBar && run.costs.length) {
    const gap = isSpaced ? [empty()] : []
    rows.push(...gap, bar(run.costs, width, look, elements), ...gap, legend(run.costs, room, look, elements))
  }
  return [...rows, ...(isSpaced ? [empty()] : []), ...actions(run, width, look, elements, act)]
}

// With too few rows the least important things go first.
const LAYOUTS = [
  { isSpaced: true, hasBar: true, hasRule: true, hasModels: true, isPadded: true },
  { isSpaced: true, hasBar: true, hasRule: true, hasModels: true },
  { hasBar: true, hasRule: true, hasModels: true },
  { hasRule: true, hasModels: true },
  { hasModels: true },
  {},
]

function plainCard(run, { columns, rows: most }, { Box, Text, Button }, act) {
  let lines = linesOf(run)
  if (lines.some(line => line.length > columns)) lines = lines.map(line => line.replace(/ *█+ */, '  ')) // no room for bars
  let rows = lines.flatMap(line => (line ? wrap([{ text: line }], columns).map(textOf) : [' ']))
  if (rows.length >= most) rows = rows.filter(row => row !== ' ')
  return (
    <Box flexDirection="column">
      {rows.map(line => <Text wrap="truncate-end">{line}</Text>)}
      <Button key="close" role="dismiss" label="Close" dimColor onPress={act.toggle} />
    </Box>
  )
}

/**
 * The open card. `space` is the room for it: `columns` and `rows`, and `width` of the whole terminal. The run's saver also
 * has what a press did: `isOn`, `isSaving`, or the `refusal`. `act` has what the buttons do. Gives back the tree, how many
 * rows it takes and how many of them the mascot has (0: there is none).
 */
export function card(run, space, look, pose, elements, act) {
  if (!run || space.width < PLAIN_BELOW) return { tree: plainCard(run, space, elements, act), height: space.rows, mascot: 0 }
  const { Box, Raster, Svg } = elements
  const colours = LOOKS[look]
  const isWide = space.columns >= MASCOT + FACTS
  const room = space.columns - (isWide ? MASCOT : 0)
  const width = Math.min(FACTS, room)
  const layouts = isWide ? LAYOUTS : LAYOUTS.slice(1)
  const all = layouts.map(layout => column(run, width, room, colours, elements, act, layout))
  const rows = all.find(rows => rows.length <= space.rows) ?? all.at(-1)
  const mascot = !isWide ? 0 : space.rows >= SIZE.rows ? SIZE.rows : space.rows >= SIZE.rows - 2 ? SIZE.rows - 2 : 0
  const facts = <Box flexDirection="column" width={room} mono>{rows}</Box>
  if (!mascot) return { tree: facts, height: rows.length, mascot }
  return {
    tree: (
      <Box flexDirection="row">
        <Box width={MASCOT} flexShrink={0} paddingLeft={2}>
          {space.isTerminal
            ? <Raster key="mascot" columns={SIZE.columns} rows={mascot} cells={cellsOf(pose, look, mascot)} />
            : <Svg source={svgOf(pose, look)} alt="Bello's mascot" width={SIZE.columns * 8} height={SIZE.rows * 16} />}
        </Box>
        {facts}
      </Box>
    ),
    height: Math.max(rows.length, mascot),
    mascot,
  }
}
