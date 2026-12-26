// The run's file (supervisor/run_line.py) as the line and the card use it. The coder can write into that file too, so
// only known words, short plain texts and numbers in range come through.
const STATES = ['running', 'done', 'failed', 'stopped']
const STEPS = ['without Bello', 'this run', 'next run']
const STAGE = /^(code|review|adversary|fixes)( \d+)?$/
/** The savers the card can turn on, by the name a run gives them: what the card says of them, and their sections of Bello's
 *  saved settings. */
const SAVERS = new Map([
  ['log distiller', { label: 'Log distiller', does: 'shorter test logs', price: 'score 1.3 to 1.7 points lower in our tests', setting: 'log_distiller' }],
])

const list = (value, limit) => (Array.isArray(value) ? value.slice(0, limit) : [])
const isPercent = (value, most) => Number.isInteger(value) && value > 0 && value <= most

function plain(value, limit = 200) {
  return typeof value === 'string' ? value.slice(0, limit).replace(/\p{C}/gu, '').replace(/[\p{Zl}\p{Zp}]/gu, ' ') : ''
}

function savingOf(value) {
  const [against, without, spent, unit] = ['against', 'without', 'spent', 'unit'].map(key => plain(value?.[key], 60))
  return isPercent(value?.percent, 100) && without && spent ? { percent: value.percent, against, without, spent, unit } : undefined
}

/** The prices of a run that is done, the one of the next run only with the saver it is for. */
function stepsOf(value, saver) {
  const steps = list(value, STEPS.length)
    .map(step => ({ name: step?.name, amount: plain(step?.amount, 20), unit: plain(step?.unit, 20), share: Number(step?.share) }))
    .filter(({ name, amount, share }) => STEPS.includes(name) && amount && share > 0 && share <= 1 && (saver || name !== 'next run'))
  return steps.some(step => step.name === 'this run') ? steps : []
}

/** Why Bello did not save a setting, in the few words that begin its own message (`- error [run] Bello run active: ...`). */
export function refusalOf(said) {
  return plain(/^- error \[[^\]]*\] ([^:]+)/m.exec(said)?.[1], 60) || 'bello config gave an error'
}

/** The run a file tells of; undefined when the file is not one of ours. */
export function runOf(data) {
  if (data?.version !== 1 || !STATES.includes(data.state) || !(data.updated > 0) || !(data.seconds >= 0)) return undefined
  const seconds = Math.min(data.seconds, 1e9)
  const named = data.state === 'done' && isPercent(data.saver?.percent, 99) ? SAVERS.get(data.saver.name) : undefined
  const steps = data.state === 'done' ? stepsOf(data.steps, named) : []
  let since = 0
  return {
    state: data.state,
    updated: data.updated,
    seconds,
    ...Object.fromEntries(['time', 'doing', 'line'].map(key => [key, plain(data[key])])),
    said: plain(data.said, 300),
    stages: list(data.stages, 4)
      .map(stage => ({ name: plain(stage?.name, 20), isNow: stage?.now === true }))
      .filter(stage => STAGE.test(stage.name)),
    stretches: list(data.stretches, 40).map(stretch => ({
      name: plain(stretch?.name, 20),
      since: (since = Math.min(seconds, Math.max(since, Number(stretch?.since) || 0))),
    })),
    steps,
    summary: list(data.summary, 12).map(line => plain(line)),
    saving: savingOf(data.saving),
    saver: steps.at(-1)?.name === 'next run' ? named : undefined,
  }
}
