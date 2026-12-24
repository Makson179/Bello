// The run's file (supervisor/run_line.py) as the line and the card use it. The coder can write into that file too, so
// only known words, short plain texts and numbers in range come through.
const STATES = ['running', 'done', 'failed', 'stopped']
const ROLES = ['coder', 'review', 'adversary', 'rest']
const STAGE = /^(code|review|adversary|fixes)( \d+)?$/
/** The savers the card can turn on, by the name a run gives them: their sections of Bello's saved settings. */
const SAVERS = new Map([['log distiller', 'log_distiller']])

const list = (value, limit) => (Array.isArray(value) ? value.slice(0, limit) : [])
const share = value => (value > 0 && value <= 1 ? value : 0)
const percent = value => (Number.isInteger(value) && value > 0 && value < 100 ? value : 0)

function plain(value, limit = 200) {
  return typeof value === 'string' ? value.slice(0, limit).replace(/\p{C}/gu, '').replace(/[\p{Zl}\p{Zp}]/gu, ' ') : ''
}

function savingOf(value) {
  const [against, without, spent, unit] = ['against', 'without', 'spent', 'unit'].map(key => plain(value?.[key], 60))
  return percent(value?.percent) && without && spent ? { percent: value.percent, against, without, spent, unit } : undefined
}

function saverOf(value) {
  const setting = SAVERS.get(value?.name)
  return setting && percent(value.percent) ? { name: value.name, percent: value.percent, note: plain(value.note), setting } : undefined
}

/** Why Bello did not save a setting, in the few words that begin its own message (`- error [run] Bello run active: ...`). */
export function refusalOf(said) {
  return plain(/^- error \[[^\]]*\] ([^:]+)/m.exec(said)?.[1], 60) || 'bello config gave an error'
}

/** The run a file tells of; undefined when the file is not one of ours. */
export function runOf(data) {
  if (data?.version !== 1 || !STATES.includes(data.state) || !(data.updated > 0) || !(data.seconds >= 0)) return undefined
  const texts = ['time', 'wrote', 'checked', 'doing', 'tests', 'checks', 'reason', 'line']
  return {
    state: data.state,
    updated: data.updated,
    seconds: data.seconds,
    ...Object.fromEntries(texts.map(key => [key, plain(data[key])])),
    stages: list(data.stages, 4)
      .map(stage => ({ name: plain(stage?.name, 20), isNow: stage?.now === true }))
      .filter(stage => STAGE.test(stage.name)),
    costs: list(data.costs, ROLES.length)
      .map(cost => ({ role: cost?.role, share: share(cost?.share), amount: plain(cost?.amount, 20) }))
      .filter(cost => ROLES.includes(cost.role) && cost.share),
    summary: list(data.summary, 12).map(line => plain(line)),
    saving: savingOf(data.saving),
    saver: saverOf(data.saver),
  }
}
