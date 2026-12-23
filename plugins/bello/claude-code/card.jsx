// All that /bello draws. It takes the run's file (supervisor/run_line.py) and gives back what to draw, so that the
// look can change here alone. `elements` are the surface's own; `toggle` opens or closes the card.

/** What there is to say, line by line: how a run is going and what it saves, or the summary of one that has ended. */
export function linesOf(run) {
  if (!run) return ['No Bello run to show in this project.']
  if (run.state !== 'running') return run.summary
  const saving = run.saving
  return saving ? [run.line, `this run ${saving.spent}, ${saving.against} ${saving.without}  (${saving.unit})`] : [run.line]
}

/** The open card. */
export function card(run, { Box, Text, Button }, toggle) {
  return (
    <Box flexDirection="column">
      {linesOf(run).map(line => (
        <Text wrap="truncate-end">{line || ' '}</Text>
      ))}
      <Button key="close" role="dismiss" label="close" dimColor onPress={toggle} />
    </Box>
  )
}

/** The closed card, where a click can open it. */
export function handle(run, { Button }, toggle) {
  return <Button key="open" label="bello ▸" plain dimColor onPress={toggle} />
}
