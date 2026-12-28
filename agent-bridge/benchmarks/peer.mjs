// Cross-machine transport replay. Each peer has a separate monotonic clock.
// A times round trips and verifies all of B's responses, B checks A's.
import { spawn } from 'node:child_process';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';
import assert from 'node:assert/strict';

const [role, code] = process.argv.slice(2);
if (!['A','B'].includes(role) || !/^\d{1,64}$/.test(code ?? '')) {
  throw Error('usage: node benchmarks/peer.mjs A|B SAME_NUMBER');
}
const start = performance.now();
const child = spawn(process.execPath, [fileURLToPath(new URL('../scripts/remote.mjs', import.meta.url)),
  '--from', role, code], {stdio:['pipe','pipe','inherit']});
const send = text => child.stdin.write(JSON.stringify({text}) + '\n');
const sequence = ["Say 'hi'",'hi',...Array.from({length:10},(_,i)=>String(i+1))];
const report = {role, model:'replay'};
const deadline = setTimeout(() => { child.kill(); throw Error('peer timed out'); }, 150000);
const peer = role==='A' ? 'B' : 'A';
let i = role==='A' ? 1 : 0;
let paired, countStart, last;
try {
  for await (const line of createInterface({input:child.stdout})) {
    const item = JSON.parse(line);
    const now = performance.now();
    if (item.verified) {
      assert.equal(item.peer,peer);
      paired = now;
      report.setup_including_peer_wait_ms = now-start;
      if (role==='A') send(sequence[0]);
      continue;
    }
    assert.ok(paired);
    assert.equal(item.from,peer);
    assert.equal(item.text, sequence[i]);
    if (role==='A') {
      if (i===1) {
        report.hi_ms = now-start;
        report.hi_warm_rtt_ms = now-paired;
        report.count_rtt_ms = [];
        countStart = now;
      } else report.count_rtt_ms.push(now-last);
      last = now;
    }
    if (i+1<sequence.length) send(sequence[i+1]);
    i+=2;
    if (i>=sequence.length) {
      if (role==='A') report.count_ms = now-countStart;
      break;
    }
  }
  assert.ok(i>=sequence.length,'incomplete transcript');
  child.stdin.end();
  const status = child.exitCode ?? await new Promise(resolve=>child.once('exit',resolve));
  assert.equal(status,0);
  console.log(JSON.stringify(report));
} finally {
  clearTimeout(deadline);
  if (child.exitCode===null) child.kill();
}
