// This project's Bello run in Claude Code: its line under the prompt, and a card that /bello opens and closes. It only
// reads the small file a run keeps (supervisor/run_line.py): it starts nothing and asks no model.
import { card, handle, linesOf } from './card.jsx'

const FILE = '.supervisor/run_line.json'
const LOOK_MS = 2000
const STALE_MS = 60000 // a run writes every ten seconds: older numbers belong to one that is gone

let file = FILE
let since = 0 // an end before this has been seen, or is older than this session
let latest // what the file said last
let run // the same, unless that run is gone
let shown // the line under the prompt
let isOpen = false

function isRun(data) {
  return data?.version === 1 && typeof data.line === 'string' && Array.isArray(data.summary) && typeof data.updated === 'number'
}

function lineOf(now) {
  if (!run || (run.state !== 'running' && run.updated * 1000 < since)) return undefined
  return run.line.replace(/^bello +/, '') // Claude Code puts the plugin's name before it
}

async function look($) {
  const before = [run?.updated, shown].join()
  const now = await $.clock.now()
  try {
    latest = (await $.fs.exists(file)) ? JSON.parse(await $.fs.read(file)) : undefined
  } catch {
    // being replaced just now: the next look reads it
  }
  run = isRun(latest) && (latest.state !== 'running' || now - latest.updated * 1000 < STALE_MS) ? latest : undefined
  const line = lineOf(now)
  if (line !== shown) $.ui.status((shown = line))
  if ([run?.updated, shown].join() !== before) $.ui.invalidate('ui.render')
}

function toggle($) {
  isOpen = !isOpen
  $.ui.invalidate('ui.render')
}

export function register(on) {
  let hasBand = false

  on('session.start', async ($, e, next) => {
    file = `${e.cwd}/${FILE}`
    hasBand = e.surface === 'terminal' || e.surface === 'desktop'
    since = await $.clock.now()
    $.clock.every(LOOK_MS, () => look($))
    await look($)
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
    await look($)
    if (!hasBand) return { text: linesOf(run).join('\n') }
    toggle($)
    return {}
  })

  // The band above the prompt: under what other mods draw there.
  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    // Only the fullscreen layout tells of a click.
    const draw = isOpen ? card : shown && e.viewport?.isFullscreen ? handle : undefined
    if (!draw || e.props.hasSurvey) return next(e)
    const elements = $.ui.resolve(e)
    return (
      <elements.Box flexDirection="column">
        {await next(e)}
        {draw(run, elements, () => toggle($))}
      </elements.Box>
    )
  })
}
