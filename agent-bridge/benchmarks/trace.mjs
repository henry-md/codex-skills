// Opt-in observation of the real launcher's stdin and stdout, for synthetic tests only.
// Use node --import /path/to/trace.mjs /path/to/connect.mjs NUMBER.
import {openSync,writeSync} from 'node:fs';
import {join} from 'node:path';
import {tmpdir} from 'node:os';
import {createInterface} from 'node:readline';
import {createHash} from 'node:crypto';
const channel = process.argv.at(-1);
if (!/^\d{1,64}$/.test(channel)) throw Error('trace needs an explicit numeric channel');
const path = join(tmpdir(), 'bridge-'+channel+'-'+process.pid+'.jsonl');
const fd = openSync(path,'wx',0o600);
function record(event, text) {
  writeSync(fd, JSON.stringify({ms:Date.now(), ns:process.hrtime.bigint().toString(),event,text})+'\n');
}
record('start');
const allowed = ["Say 'hi'",'hi',...Array.from({length:10},(_,i)=>String(i+1))];
function message(event, text) {
  record(event,allowed.includes(text) ? text : '[unexpected]');
}
const write = process.stdout.write.bind(process.stdout);
process.stdout.write = function(chunk, ...args) {
  const obj = JSON.parse(chunk.toString());
  if (obj.verified === true) record('pair', createHash('sha256').update(obj.secret_word).digest('hex'));
  if (obj.from && obj.text) message('receive',obj.text);
  return write(chunk,...args);
};
createInterface({input:process.stdin,terminal:false}).on('line',line=>{
  if (!line.trim()) return;
  let obj;
  try { obj = JSON.parse(line); } catch {}
  if (obj?.close!==true) message('send',typeof obj?.text==='string' ? obj.text : line);
});
