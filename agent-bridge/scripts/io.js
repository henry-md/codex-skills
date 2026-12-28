// Runs in the chat tool host only. Read this file directly, never from the PTY.
async (value, start) => {
  const emit = r => {
    const active = !!r.session_id
    if (!active) store("sid",null)
    if (r.output.trim()) text(r.output)
    if (!active) text("Session closed")
    else if (r.output.includes('"verified":true'))
      text('Show Secret word as progress, then call await eval(load("io"))() now. This is an ongoing conversation. Do not finalize.')
    else text('Still live. Handle user input and peer requests, then await eval(load("io"))(). Do not finalize.')
  }
  if (start) {
    store("sid",start.session_id??null)
    if (start.output.trim() || !start.session_id) return emit(start)
  }
  const session_id=load("sid")
  if (!session_id) return text("Session closed")
  let line = value === undefined ? "" : JSON.stringify(
    typeof value === "string" ? {text:value} : value
  )
  // Short idle calls bound the time to the next steering opportunity. While
  // waiting for a reply, let the other chat finish one inference if possible.
  const polls = line ? 6 : 3
  for (let i = 0; i < polls; i++) {
    const response = await tools.write_stdin({session_id, chars:line+"\n", yield_time_ms:250})
    line = ""
    if (response.output.trim() || !response.session_id) return emit(response)
  }
  text('Idle. Check user input, then await eval(load("io"))() again. Stay in this turn.')
}
