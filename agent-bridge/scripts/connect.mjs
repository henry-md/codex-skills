#!/usr/bin/env node
// One entry point for agent chats. Pick a verified pair and keep that exact
// process alive. No chat text is forwarded to an unselected transport.
import {alternating,escapeChat} from './alternating.mjs';
import {spawn} from 'node:child_process';
import {createInterface} from 'node:readline';
import {randomBytes} from 'node:crypto';
import {fileURLToPath} from 'node:url';

const args = process.argv.slice(2);
const live = args[0] === '--live';
if (live) args.shift();
const mode = ['local','remote'].includes(args[0]) ? args.shift() : 'auto';
const number = args.shift();
if (args.length || (number !== undefined && !/^\d{1,64}$/.test(number))) {
  console.error('usage: node connect.mjs [--live] [local|remote] [NUMBER]');
  process.exit(2);
}
const here = fileURLToPath(new URL('.',import.meta.url));
const canLocal = process.platform !== 'win32' && mode !== 'remote';
const canRemote = mode !== 'local' && process.env.CODEX_SANDBOX_NETWORK_DISABLED !== '1';
if (!canRemote && !canLocal) {
  console.error('No usable route. Remote needs outbound HTTPS. Local needs macOS or Linux.');
  process.exit(1);
}

const channel = number ?? BigInt('0x'+randomBytes(16).toString('hex')).toString();
const running = new Set(), errors = [];
let selected, selectedRoute, remoteTimer, stopping = false;
const print = obj => process.stdout.write(JSON.stringify(obj)+'\n');

const series = alternating(text => selected.stdin.write(JSON.stringify({text})+'\n'), print, 60000,
  {acceptRange:live,remote:()=>selectedRoute==='remote'});
function stop(status) {
  if (stopping) return;
  stopping = true;
  series.end();
  clearTimeout(remoteTimer);
  for (const child of running) child.kill();
  input.close();
  process.stdin.pause();
  process.exitCode = status;
}

function launch(route) {
  const local = route === 'local';
  const child = spawn(local ? 'bash' : process.execPath,
    [local ? './local' : 'remote.mjs', '--from', randomBytes(8).toString('hex'), channel],
    {cwd:here,stdio:'pipe'});
  running.add(child);
  let reason = '';
  child.stderr.on('data', chunk => { reason=(reason+chunk).slice(-500); });
  child.stdin.on('error', () => {}); // process close reports the cause
  child.on('error', err => {reason=err.message;});
  createInterface({input:child.stdout}).on('line', line => {
    if (stopping || (selected && selected!==child)) return;
    let packet;
    try {packet=JSON.parse(line);} catch {reason='unexpected bridge output';child.kill();return;}
    if (!selected) {
      if (packet.verified!==true || !packet.secret_word || !packet.peer) return;
      selected=child;
      selectedRoute=route;
      clearTimeout(remoteTimer);
      for (const other of running) if (child!==other) other.kill();
      print({...packet,route});
      return;
    }
    if (packet.disconnected) series.end('Disconnected');
    if (!series.incoming(packet)) print(packet);
  });
  child.on('close', status => {
    running.delete(child);
    if (stopping || (selected && selected!==child)) return;
    if (selected) {
      if (status!==0) console.error(reason.trim() || 'bridge closed unexpectedly');
      return stop(status ?? 1);
    }
    errors.push(route+': '+(reason.trim() || 'no peer'));
    if (local && /channel already in use|use different --from/.test(reason)) {
      console.error(errors.join('\n'));
      return stop(1);
    }
    if (remoteTimer) {
      clearTimeout(remoteTimer);
      startRemote();
    } else if (!running.size) {
      console.error(errors.join('\n'));
      stop(1);
    }
  });
}
function startRemote() {
  remoteTimer=undefined;
  if (!stopping && !selected) launch('remote');
}
// Unmodified PTYs echo each send, which a chat can mistake for a reply.
if (process.stdin.isTTY) {
  process.stdin.setRawMode(true);
  process.stdin.on('data', chunk => {
    if (chunk.includes('\x03') || chunk.includes('\x04')) stop(0);
  });
  process.once('exit', () => process.stdin.setRawMode(false));
}
const input = createInterface({input:process.stdin,terminal:false});
input.on('line', line => {
  if (!line.trim()) return; // short PTY polls are harmless even before pairing
  if (!selected) {
    if (line.trim()==='{"close":true}') return stop(0);
    console.error('wait for verified pairing');
    return;
  }
  let frame;
  if (line.trimStart().startsWith('{')) {
    try { frame=JSON.parse(line); } catch {}
  }
  if (frame && typeof frame==='object' && series.input(frame)) return;
  const payload=JSON.stringify(frame?.close===true ? {close:true} :
    {text:escapeChat(typeof frame?.text==='string' ? frame.text : line)});
  if (Buffer.byteLength(payload)>=65536) {
    print({error:'Message too large. Use a JSON line under 64 KiB.',connected:true});
    return;
  }
  selected.stdin.write(payload+'\n');
});
input.on('close', () => {
  if (selected && !stopping) selected.stdin.end();
  else stop(0);
});
for (const signal of ['SIGINT','SIGTERM','SIGHUP']) process.once(signal,()=>stop(0));
if (!number) print({channel,waiting:true});
if (canLocal) launch('local');
if (canRemote) {
  if (canLocal) remoteTimer=setTimeout(startRemote,100);
  else startRemote();
}
