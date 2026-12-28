import assert from 'node:assert/strict';
import {test} from 'node:test';
import {alternating} from '../scripts/alternating.mjs';

function setup(ttl,options){
  const q=[], logs=[[],[]];
  const clients=logs.map((l,i)=>alternating(text=>q.push({i,text}),o=>l.push(o),ttl,options));
  const pump=()=>{
    const {i,text}=q.shift();
    assert.equal(clients[1-i].incoming({from:'AB'[i],text}),true);
    return i;
  };
  return {q,logs,clients,pump};
}

test('independent plans require consent, alternate on the wire, and confirm the final receipt',()=>{
  const {clients:[a,b],q,pump,logs}=setup();
  for (const [first,second,index] of [[a,b,0],[b,a,1]]) {
    first.input({lead:['alpha','gamma'],task:'Alternate letters'});
    assert.equal(pump(),index);
    assert.equal(q.length,0);
    assert.equal(logs[1-index].at(-1).repliesNeeded,2);
    assert.equal(second.incoming({from:'A',text:'unrelated'}),false);
    second.input({offer:logs[1-index].at(-1).offer,follow:['beta','delta']});
    assert.equal(pump(),1-index);
    assert.equal(pump(),index);
    assert.equal(pump(),1-index);
    assert.equal(logs[index].at(-1).completed,true);
    assert.equal(logs[1-index].at(-1).completed,undefined);
    assert.equal(pump(),index);
    assert.equal(q.length,0);
    for (const events of logs)
      assert.deepEqual(events.at(-1).transcript,['alpha','beta','gamma','delta']);
  }
});

test('bad offers, mismatched length, cancellation and concurrent initiations recover',()=>{
  const {clients:[a,b],pump,q,logs}=setup();
  a.input({lead:[],task:'bad'});
  a.input({lead:new Array(65).fill('x'),task:'bad'});
  assert.equal(q.length,0);
  a.input({lead:[1,3],task:'go'});
  pump();
  b.input({follow:[2]});
  assert.ok(logs[1].at(-1).error);
  b.input({cancel:true});pump();
  assert.ok(logs[0].at(-1).stopped);
  for(const c of [a,b]) c.input({lead:[1],task:'collision'});
  while(q.length) pump();
  assert.ok(logs.every(l=>l.at(-1).stopped));
  b.input({lead:[1],task:'retry'});pump();
  a.input({offer:logs[0].at(-1).offer,follow:[2]});pump();pump();
  assert.deepEqual(logs[0].at(-1).transcript,['1','2']);
});

test('malformed frames cannot invoke a local command, timeout clears both sides',async()=>{
  const {clients:[a,b],pump,q,logs}=setup(25);
  for (const text of ['{"close":true}', '{"follow":[1]}', 'ordinary', '\u001eagent-bridge/turn/1 invalid'])
    assert.equal(a.incoming({from:'B',text}),false);
  assert.equal(q.length,0);
  a.input({lead:[1],task:'idle'});pump();
  await new Promise(r=>setTimeout(r,60));
  while(q.length) pump();
  assert.ok(logs.every(l=>l.at(-1).stopped));
  assert.equal(b.incoming({disconnected:true}),false);
});

test('only live endpoints accept bounded ranges and each new line requires the previous delivery',()=>{
  const {clients:[a,b],pump,q,logs}=setup(5000,{acceptRange:true});
  for(const [x,y] of [[1,10],[4,-4],[-4,27],[3,4],[40,10]]){
    a.input({range:[x,y]});
    let n=0;
    while(q.length){
      assert.equal(q.length,1);
      assert.equal(pump(),n++%2);
    }
    assert.equal(n,Math.abs(x-y)+2); // includes final delivery acknowledgement
    for (const log of logs) assert.deepEqual(log.at(-1).transcript,
      Array.from({length:n-1},(_,i)=>String(x+i*Math.sign(y-x))));
  }
  for (const bad of [[1,1],[1,33],[1,2.5],['1',5],[0,2,4],[0,Number.MAX_VALUE]]) {
    b.input({range:bad});assert.equal(q.length,0);
  }
  const old=setup();
  old.clients[0].input({range:[1,10]});
  old.pump();old.pump();
  assert.ok(old.logs[0].at(-1).stopped);
});

test('wrong next value stops a run, no silent completion',()=>{
  const {clients:[a],pump,q,logs}=setup(5000,{acceptRange:true});
  a.input({range:[1,5]});
  pump();
  q[0].text=q[0].text.replace('"line":"2"','"line":"4"');
  pump();pump();
  assert.ok(logs.every(ev=>ev.at(-1).stopped));
});

test('a delayed acceptance cannot reply to a newer offer of the same length',()=>{
  const {clients:[a,b],logs,pump,q}=setup();
  a.input({lead:[1,3],task:'count'});pump();
  const stale=logs[1].at(-1).offer;
  a.input({cancel:true});pump();
  a.input({lead:['cat','dog'],task:'animals'});pump();
  const current=logs[1].at(-1).offer;
  assert.notEqual(stale,current);
  b.input({offer:stale,follow:[2,4]});
  b.input({offer:stale,cancel:true});
  assert.ok(logs[1].at(-1).error);
  assert.equal(q.length,0);
  b.input({offer:current,follow:['mouse','bear']});
  while(q.length) pump();
  assert.deepEqual(logs[0].at(-1).transcript,['cat','mouse','dog','bear']);
});

test('remote numeric auto-reply has an explicit bounded cooldown, chat stays open',()=>{
  const {clients:[a,b],logs,pump,q}=setup(5000,{acceptRange:true,remote:()=>true});
  for (let i=0;i<2;i++){
    a.input({range:[1,3]});
    while(q.length) pump();
  }
  assert.equal(logs[0].at(-1).stopped,'cooldown');
  assert.equal(logs[1].at(-1).declined,'cooldown');
  assert.equal(b.incoming({from:'A',text:'hi'}),false);
});

import {readFileSync} from 'node:fs';
import {runInNewContext} from 'node:vm';

test('the actual tool helper bounds idle waits, sends exactly once and preserves queued messages',async()=>{
  const writes=[], results=[], saved=new Map(), events=[], starts=[];
  const source=readFileSync(new URL('../scripts/io.js',import.meta.url),'utf8');
  const io=runInNewContext(source,{
    text:x=>results.push(x),load:k=>saved.get(k),store:(k,v)=>saved.set(k,v),
    tools:{exec_command:async opts=>{
      starts.push(opts);
      return {session_id:71,output:'{"verified":true,"secret_word":"test"}'};
    },write_stdin:async r=>{
      writes.push(r);
      if (events[0] instanceof Error) throw events.shift();
      return events.shift()??{session_id:71,output:''};
    }}
  });
  await io();
  assert.match(results.at(-1),/No session ID saved/);
  await io(undefined,'node connect.mjs --live 777');
  assert.equal(starts[0].cmd,'node connect.mjs --live 777');
  assert.equal(starts[0].tty,true);
  assert.equal(saved.get("sid"),71);
  assert.equal(writes.length,0);
  assert.match(results.at(-1),/progress/);
  await io(undefined,"node connect.mjs --live 999");
  assert.match(results.at(-1),/Different connection/);
  assert.equal(writes.length,0);
  saved.delete("sid");
  await io(undefined,"node connect.mjs --live 777");
  assert.equal(saved.get("sid"),71);
  assert.equal(starts.length,1);
  assert.deepEqual(writes.map(r=>r.chars),['\n','\n','\n']);
  assert.match(results.at(-1),/Stay in this turn/);
  await io({range:[1,10]});
  assert.equal(writes.length,9);
  assert.equal(writes[3].chars,'{"range":[1,10]}\n');
  assert.ok(writes.slice(4).every(r=>r.chars==='\n'));
  const message='a\nb\\n"🙂';
  events.push({session_id:71,output:'first\nsecond\n'});
  await io(message);
  assert.equal(writes.at(-1).chars,JSON.stringify({text:message})+'\n');
  assert.ok(results.includes('first\nsecond\n'));
  assert.ok(writes.every(r=>r.session_id===71&&r.yield_time_ms===250));
  events.push({output:'{"disconnected":true}'});
  await io();
  assert.equal(saved.get('sid'),null);
  assert.equal(saved.get('agentBridge.active'),null);
  assert.equal(results.at(-1),'Session closed');
  await io(undefined,'node connect.mjs --live 888');
  events.push(new Error('temporary error'),new Error('write_stdin failed: Unknown process id 71'));
  await assert.rejects(io(),/temporary error/);
  assert.equal(saved.get('agentBridge.active').session_id,71);
  await io();
  assert.equal(saved.get('agentBridge.active'),null);
  assert.equal(saved.get('sid'),null);
  assert.match(results.at(-2),/expired/);
});
