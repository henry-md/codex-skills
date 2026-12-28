// Runs in the chat tool host only. Read this file directly, never from the PTY.
async (value, open) => {
  const key = "agentBridge.active"
  const current = load(key)
  if (current && open && typeof open === "string" && current.command !== open) {
    return text("Different connection already open. Close it before switching channels. No messages read or sent.")
  }
  const emit = r => {
    const active = r.session_id != null
    if (!active) { store(key,null); store("sid",null) }
    if (r.output.trim()) text(r.output)
    if (!active) text("Session closed")
    else if (r.output.includes('"verified":true'))
      text('Show Secret word as progress, then call await eval(load("io"))() now. This is an ongoing conversation. Do not finalize.')
    else text('Still live. Handle user input and peer requests, then await eval(load("io"))(). Do not finalize.')
  }
  if (current) store("sid",current.session_id)
  if (open && !current) {
    // Also accept an already-started session from the preceding skill revision.
    const start=typeof open==="string" ? await tools.exec_command({cmd:open,tty:true,yield_time_ms:250}) : open
    if (start.session_id != null) store(key,{session_id:start.session_id,command:typeof open==="string"?open:null})
    store("sid",start.session_id??null)
    if (start.output.trim() || start.session_id == null) return emit(start)
  }
  const session_id=load("sid")
  if (session_id == null) return text('No session ID saved. If a launcher is already running, use store("sid", its original session_id) and listen again. Never relaunch over a live session.')
  let line = value === undefined ? "" : JSON.stringify(
    typeof value === "string" ? {text:value} : value
  )
  // Short idle calls bound the time to the next steering opportunity. While
  // waiting for a reply, let the other chat finish one inference if possible.
  const polls = line ? 6 : 3
  for (let i = 0; i < polls; i++) {
    let response
    try {
      response = await tools.write_stdin({session_id, chars:line+"\n", yield_time_ms:250})
    } catch (error) {
      if (!/Unknown process id/i.test(String(error))) throw error
      return emit({output:"The host expired this session. Reconnect on a fresh channel."})
    }
    line = ""
    if (response.output.trim() || response.session_id == null) return emit(response)
  }
  text('Idle. Check user input, then await eval(load("io"))() again. Stay in this turn.')
}
