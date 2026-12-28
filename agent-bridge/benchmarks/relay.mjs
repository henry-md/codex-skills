// Run the real remote CLI against a local HTTP/2 fixture in each child. Two
// inherited pipes stand in for the broker's fanout. No DNS, TLS or Internet.
import assert from 'node:assert/strict';
import {createReadStream, writeSync} from 'node:fs';
import {performServerHandshake} from 'node:http2';
import {createInterface} from 'node:readline';
import {duplexPair} from 'node:stream';
import {relay, run} from '../scripts/remote.mjs';

function testSocket() {
  const [client, server] = duplexPair();
  const http = performServerHandshake(server);
  let subscriber, topic;
  http.on('stream', (stream,h) => {
    if (h[':method'] === 'GET') {
      assert.match(h[':path'], /^\/ab-[a-f0-9]{40}\/json$/);
      topic = h[':path'].slice(0,-5);
      subscriber = stream;
      stream.respond({':status':200});
      stream.write('{"event":"open"}\n');
      const incoming = createReadStream(null,{fd:Number(process.env.BENCH_RX)});
      createInterface({input:incoming}).on('line', line => {
        const packet = JSON.parse(line);
        assert.equal(packet.topic,topic);
        if (!stream.closed) stream.write(line+'\n');
      });
      return;
    }
    assert.equal(h[':method'],'POST');
    assert.equal(h[':path'],topic);
    assert.equal(h.cache,'no');
    assert.equal(h.firebase,'no');
    let body='';
    stream.on('data',chunk => {body+=chunk;});
    stream.on('end',() => {
      assert.ok(Buffer.byteLength(body)<=4096);
      const line=JSON.stringify({topic,event:'message',message:body})+'\n';
      subscriber.write(line);
      try { writeSync(Number(process.env.BENCH_TX),line); }
      catch (e) { if(e.code!=='EPIPE') throw e; }
      stream.respond({':status':200});
      stream.end('{}');
    });
  });
  client.alpnProtocol='h2';
  client.setNoDelay=()=>{};
  queueMicrotask(()=>client.emit('secureConnect'));
  return client;
}
run(process.argv.slice(2), (...args)=>relay(...args,testSocket));
