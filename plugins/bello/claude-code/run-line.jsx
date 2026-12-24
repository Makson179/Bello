// This project's Bello run in Claude Code: its line under the prompt, and a card that /bello opens and closes. It reads the
// small file a run keeps (supervisor/run_line.py), asks no model, and starts something only when a button of the card is
// pressed. card.jsx does the drawing.
import { card, lineButton, lineOf, lineRow, linesOf } from './card.jsx'
import { cellsOf, PACE, poseAt } from './mascot.js'
import { refusalOf, runOf } from './run.js'

const FILE = '.supervisor/run_line.json'
const LOOK_MS = 2000
const STALE_MS = 60000 // a run writes every ten seconds: older numbers belong to one that is gone
const SAVE_MS = 180000 // saving a setting looks at the live model catalog
const BAND = 'above-prompt' // what Claude Code calls the place of the card

let project = ''
let since = 0 // an end before this has been seen, or is older than this session
let latest // what the file said last
let run // the same, unless that run is gone
let hasLine = false

let background = 'unknown' // or dark, or light
let isFullscreen // undefined until the band is drawn first
let hasStatusLine = false // stays false in an older Claude Code, which has no such place
let status // the text there instead

let isOpen = false
let timer // moves the mascot
let tick = 0
let pose = ''
let mascotRows = 0 // how much of the mascot is on screen
let isStill = false // the person asked for less motion
let map // the map's server, once it was opened here
let pressed = {} // what a press on the saver's button did: isOn, isSaving, refusal

async function look($) {
  const before = [run?.updated, run?.state, hasLine].join()
  const now = await $.clock.now()
  try {
    latest = (await $.fs.exists(`${project}/${FILE}`)) ? runOf(JSON.parse(await $.fs.read(`${project}/${FILE}`))) : undefined
  } catch {
    // being replaced just now: the next look reads it
  }
  const state = run?.state
  run = latest && (latest.state !== 'running' || now - latest.updated * 1000 < STALE_MS) ? latest : undefined
  hasLine = Boolean(run) && (run.state === 'running' || run.updated * 1000 >= since)
  if (run?.state !== state) tick = 0
  if (run?.state === 'running') pressed = {} // it will name its own saver
  // Claude Code puts the plugin's name before this text.
  const text = hasLine && isFullscreen === false && !hasStatusLine
    ? lineOf(run, Infinity).slice(1).map(part => part.text).join('').trim() : undefined
  if (text !== status) $.ui.status((status = text))
  if ([run?.updated, run?.state, hasLine].join() !== before) $.ui.invalidate('ui.render')
}

async function readSettings($) {
  try {
    const settings = Object.fromEntries((await $.config.list()).map(row => [row.key, row.value]))
    background = /^(dark|light)/.exec(settings.theme)?.[1] ?? 'unknown'
    isStill ||= settings.reduceMotion === true
  } catch {
    // an older Claude Code: colours for any background
  }
}

function toggle($) {
  isOpen = !isOpen
  tick = 0
  mascotRows = 0
  timer?.cancel()
  timer = isOpen ? $.clock.every(1000 / PACE, () => move($)) : undefined
  $.ui.invalidate('ui.render')
}

/** The next picture of the mascot, when it is another one. */
async function move($) {
  tick += 1
  if (!run || !mascotRows || poseAt(run.state, tick, isStill) === pose) return
  pose = poseAt(run.state, tick, isStill)
  try {
    await $.ui.blit({ requestId: BAND, key: 'mascot', cells: cellsOf(pose, background, mascotRows) })
  } catch {
    // the card has gone from the screen
  }
}

/** Starts `bello ui`, which opens the map in the browser and serves it until this session ends. */
async function openMap($) {
  await map?.return() // the one before ends
  const server = (map = $.process.spawn({ argv: ['bello', 'ui', project], cwd: '/' }))
  let isWell = true
  try {
    let piece
    do piece = await server.next()
    while (!piece.done)
    isWell = !piece.value?.code
  } catch {
    isWell = false
  }
  if (!isWell) $.ui.toast('The map did not start. In a terminal: bello ui')
}

/** Saves the saver's switch as `bello config --apply` does: it holds for all runs of the project from now on. */
async function turnSaver($, isOn) {
  if (!run?.saver || pressed.isSaving) return
  const was = pressed.isOn
  const input = JSON.stringify({ [run.saver.setting]: { enabled: isOn } })
  pressed = { isOn: was, isSaving: true }
  $.ui.invalidate('ui.render')
  try {
    const done = await $.process.run(['bello', 'config', '--apply', '-'], { cwd: project, stdin: input, timeoutMs: SAVE_MS })
    pressed = done.exitCode ? { isOn: was, refusal: refusalOf(done.stdout) } : { isOn }
  } catch {
    pressed = { isOn: was, refusal: 'bello did not answer' }
  }
  $.ui.invalidate('ui.render')
}

export function register(on) {
  let hasBand = false

  on('session.start', async ($, e, next) => {
    project = e.cwd
    hasBand = ['terminal', 'desktop', 'vscode'].includes(e.surface)
    since = await $.clock.now()
    $.clock.every(LOOK_MS, () => look($))
    await Promise.all([look($), readSettings($)])
    await $.command.register({ name: 'bello', description: "Open or close the card of this project's Bello run", immediate: true })
    return next(e)
  })

  on('prompt.submit', async ($, e, next) => {
    if (e.origin?.kind === 'composer' || e.origin?.kind === 'bridge') {
      since = await $.clock.now()
      await look($)
    }
    return next(e)
  })

  on('command.run', { command: 'bello' }, async $ => {
    await Promise.all([look($), readSettings($)])
    if (!hasBand) return { text: linesOf(run).join('\n') }
    toggle($)
    return {}
  })

  on('config.set', { key: 'theme' }, async ($, e, next) => {
    const result = await next(e)
    await readSettings($)
    $.ui.invalidate('ui.render')
    return result
  })

  on('ui.message', { element: 'still' }, async ($, e) => {
    isStill = e.data?.isStill === true
    return {}
  })

  // Under the prompt, beneath the person's own status line.
  on('ui.render', { component: 'StatusLine' }, async ($, e, next) => {
    hasStatusLine = true
    const own = await next(e)
    const rows = e.props.text ? e.props.text.trimEnd().split('\n').length : 0
    if (!hasLine || e.viewport?.isFullscreen || rows >= e.props.maxRows) return own
    const elements = $.ui.resolve(e)
    return (
      <elements.Box flexDirection="column">
        {own}
        {lineRow(run, e.props.columns, background, elements)}
      </elements.Box>
    )
  })

  // Above the prompt: the card, and in the fullscreen layout the line, since only there a press is heard.
  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    isFullscreen = e.viewport?.isFullscreen
    const isTerminal = e.surface === 'terminal'
    const canPress = hasLine && (isFullscreen || !isTerminal)
    if (e.props.hasSurvey || (!isOpen && !canPress)) return next(e)
    const elements = $.ui.resolve(e)
    const { Box, Client } = elements
    const { bodyColumns: columns, maxRows } = e.props
    const line = canPress ? lineButton(run, columns, background, elements, () => toggle($)) : undefined
    if (!isOpen) return <Box flexDirection="column">{await next(e)}{line}</Box>

    if (run) pose = poseAt(run.state, tick, isStill || !isTerminal)
    const space = { columns, width: e.viewport?.columns ?? columns, rows: maxRows, isTerminal }
    const act = { toggle: () => toggle($), openMap: () => void openMap($), turnSaver: isOn => void turnSaver($, isOn) }
    const drawn = card(run?.saver ? { ...run, saver: { ...run.saver, ...pressed } } : run, space, isTerminal ? background : 'unknown', pose, elements, act)
    mascotRows = isTerminal ? drawn.mascot : 0
    return (
      <Box flexDirection="column">
        {await next(e)}
        {drawn.tree}
        {line && drawn.height + 1 < maxRows ? <Box height={1} /> : ''}
        {line && drawn.height < maxRows ? line : ''}
        {isTerminal ? <Box height={0}><Client key="still" module="./still.jsx" width={0} height={0} /></Box> : ''}
      </Box>
    )
  })
}
