import assert from 'node:assert/strict';
import test from 'node:test';
import {endpoint} from '../scripts/remote.mjs';

function pair(late=false){
  const events = [[],[]], queue = [];
  const peers = ['A','B'].map((name,i)=>endpoint({code:'5026',name,
    publish: body=>queue.push(body), output: event=>events[i].push(event)}));
  function pump() {
    while(queue.length) {
      const body=queue.shift();
      assert.ok(body.length<=4096);
      peers.forEach(p=>p.receive(body));
    }
  }
  peers[0].open();
  if(late)queue.shift(); // first hello not cached
  peers[1].open();
  pump();
  assert.ok(events.every(v=>v.length===1));
  assert.ok(events[0][0].verified && events[1][0].verified);
  assert.equal(events[0][0].secret_word,events[1][0].secret_word);
  assert.equal(events[0][0].peer,'B');
  return {peers,events,queue,pump};
}

test('staggered join, simultaneous sends, large Unicode message and disconnect',()=>{
  const {peers,events,queue,pump}=pair(true);
  const text='private transcript 🐋\n'.repeat(2000);
  peers[0].send(text);
  peers[1].send('hi');
  assert.ok(queue.every(x=>!x.includes('private transcript')));
  pump();
  assert.deepEqual(events[1][1],{from:'A',text});
  assert.deepEqual(events[0][1],{from:'B',text:'hi'});
  peers[0].close();
  pump();
  assert.ok(events[1][2].disconnected);
});

test('fresh pairs, duplicate suppression and ordered delivery',()=>{
  const a=pair(), b=pair();
  assert.notEqual(a.events[0][0].secret_word,b.events[0][0].secret_word);
  a.peers[0].send('1');
  const body=a.queue[0];
  a.pump();
  a.peers[1].receive(body);
  b.peers[1].receive(body);
  assert.equal(a.events[1].length,2);
  assert.equal(b.events[1].length,1);
  a.peers[0].send('2');
  a.peers[0].send('3');
  assert.throws(()=>a.peers[1].receive(a.queue[1]),/message gap/);
});

test('invalid messages fail closed',()=>{
  const {peers,events,queue}=pair();
  assert.throws(()=>peers[0].send('a'.repeat(65537)));
  peers[0].send('hello');
  assert.throws(()=>peers[1].receive(queue[0].slice(0,-8)+'AAAAAAAA'));
  assert.equal(events[1].length,1);
});
