// claude plugin test plugins/bello
import { expect, mock, test } from 'claude-code/testing'

const START = 1_000_000_000
const SAVING = { percent: 33, against: 'all on Opus 5.5', without: '$8.80', spent: '$5.90', unit: 'API prices', share: 0.67 }
const RUNNING = { version: 1, state: 'running', line: 'bello  code ●  34 min', summary: [], saving: SAVING }
const DONE = {
  version: 1,
  state: 'done',
  line: 'bello done in 47 min, saved 33%',
  summary: ['bello  done in 47 min.', '', 'saved 33%', 'See the whole run: bello ui'],
  saving: SAVING,
}

/** A session of Claude Code in a folder whose run file the test writes. */
function session(on: any) {
  const clock = mock.clock(on, { now: START })
  const at = { clock, text: undefined as string | undefined, drawn: 0, file: undefined as string | undefined }
  on('fs.exists', () => ({ value: at.file !== undefined }))
  on('fs.read', () => ({ value: at.file }))
  on('ui.status', (_$: unknown, e: { text?: string }) => {
    at.text = e.text
    at.drawn += 1
    return { value: undefined }
  })
  on('command.register', () => ({ value: undefined }))
  on('ui.render', () => ({ type: 'Text', props: {}, children: ['another mod'] }))
  on('session.start', (_$: unknown, e: { cwd: string }) => ({ cwd: e.cwd }))
  on('prompt.submit', (_$: unknown, e: { text: string }) => ({ text: e.text }))
  return Object.assign(at, {
    write: (run: object, ms = 0) => (at.file = JSON.stringify({ updated: (clock.now() + ms) / 1000, ...run })),
  })
}

const begin = ($: any, surface: string | null = 'terminal') => $.session.start({ cwd: '/project', surface, isInteractive: surface !== null })
const command = ($: any) => $.command.run({ command: 'bello', args: '', origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 100 } })
/** What the band above the prompt shows; the kit names what is drawn beneath the plugin last. */
const band = async ($: any, isFullscreen = true) => {
  const ui = await $.ui.mount({
    plugin: 'bello', surface: 'terminal', component: 'AbovePrompt', viewport: { columns: 100, rows: 30, isFullscreen },
    props: { hasSurvey: false, isWorking: false, maxRows: 15, bodyColumns: 95, scroll: { offset: 0, bodyRows: 14 }, view: {} },
  })
  const texts = async () => (await ui.findAll({ type: 'Text' })).map((one: any) => one.text)
  return { texts, find: ui.find, press: ui.press }
}
const send = ($: any, kind = 'composer') => $.prompt.submit({ text: 'go on', wait: false, origin: { kind } })

test('the line follows a run and its end goes with the next prompt', async ($, on) => {
  const at = session(on)
  await begin($)
  expect(at.drawn).toBe(0)
  at.write(RUNNING)
  await at.clock.advance(2000)
  expect(at.text).toBe('code ●  34 min')
  await send($)
  await at.clock.advance(4000)
  expect([at.text, at.drawn]).toEqual(['code ●  34 min', 1])
  at.write(DONE)
  await at.clock.advance(2000)
  expect(at.text).toBe('done in 47 min, saved 33%')
  await send($, 'task-notification')
  expect(at.text).toBe('done in 47 min, saved 33%')
  await send($)
  expect(at.text).toBe(undefined)
  await at.clock.advance(60000)
  expect(at.drawn).toBe(3)
})

test('nothing is shown for an old run, a run that is gone or a broken file', async ($, on) => {
  const at = session(on)
  at.write(DONE, -1000)
  await begin($)
  await at.clock.advance(2000)
  for (const file of ['{', 'null', '{"version":2,"state":"running","line":"x","updated":9e9}']) {
    at.file = file
    await at.clock.advance(2000)
  }
  expect(at.drawn).toBe(0)
  at.write(RUNNING)
  await at.clock.advance(2000)
  expect(at.text).toBe('code ●  34 min')
  await at.clock.advance(60000)
  expect(at.text).toBe(undefined)
})

test('/bello opens the card, which follows the run, and closes it again', async ($, on) => {
  const at = session(on)
  await begin($)
  const ui = await band($)
  expect(await ui.texts()).toEqual(['another mod'])
  at.write(RUNNING)
  expect(await command($)).toEqual({})
  expect(await ui.texts()).toEqual([RUNNING.line, 'this run $5.90, all on Opus 5.5 $8.80  (API prices)', 'another mod'])
  at.write({ ...RUNNING, line: 'bello  code ✓  review ●  35 min', saving: null })
  await at.clock.advance(2000)
  expect(await ui.texts()).toEqual(['bello  code ✓  review ●  35 min', 'another mod'])
  at.write(DONE)
  await at.clock.advance(2000)
  expect(await ui.texts()).toEqual(['bello  done in 47 min.', ' ', 'saved 33%', 'See the whole run: bello ui', 'another mod'])
  await command($)
  expect(await ui.texts()).toEqual(['another mod'])
})

test('a click opens and closes the card while there is a line, in fullscreen only', async ($, on) => {
  const at = session(on)
  await begin($)
  const ui = await band($)
  expect(await ui.find({ key: 'open' })).toBe(undefined)
  at.write(RUNNING)
  await at.clock.advance(2000)
  expect(await (await band($, false)).find({ key: 'open' })).toBe(undefined)
  await ui.press({ key: 'open' })
  expect((await ui.texts())[0]).toBe(RUNNING.line)
  await ui.press({ key: 'close' })
  expect(await ui.texts()).toEqual(['another mod'])
})

test('without a run the card says so, and where there is no band /bello answers with text', async ($, on) => {
  const at = session(on)
  await begin($, null)
  expect(await command($)).toEqual({ text: 'No Bello run to show in this project.' })
  at.write(DONE)
  expect(await command($)).toEqual({ text: DONE.summary.join('\n') })
})
