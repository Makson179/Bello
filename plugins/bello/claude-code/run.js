// The run's file (supervisor/run_line.py) as the line and the card use it. The coder can write into that file too, so
// only known words, short plain texts and numbers in range come through.
const STATES = ['running', 'done', 'failed', 'stopped']
const ROLES = ['coder', 'review', 'adversary', 'rest']
const STAGE = /^(code|review|adversary|fixes)( \d+)?$/
/** What turns a saver on. Only these commands are ever shown, never one that stands in the file alone. */
const COMMANDS = ['bello --log-distiller']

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
  const [name, note] = [plain(value?.name, 40), plain(value?.note)]
  return name && percent(value?.percent) && COMMANDS.includes(value.command) ? { ...value, name, note } : undefined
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
