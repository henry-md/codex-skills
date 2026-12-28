// Account-free channel. No dependencies. Run the same command on both computers.
import {
  createCipheriv, createDecipheriv, createHash, createPublicKey, diffieHellman,
  generateKeyPairSync, hkdfSync, randomBytes,
} from 'node:crypto';
import { connect } from 'node:http2';
import { connect as dial } from 'node:tls';
import { createInterface } from 'node:readline';
import { parseArgs } from 'node:util';
import { pathToFileURL } from 'node:url';
import { realpathSync } from 'node:fs';

const prefix = 'agent-bridge-v1';
const maxBytes = 65536;
const keyPattern = /^[A-Za-z0-9_-]{43}$/;
const label = () => BigInt('0x' + randomBytes(16).toString('hex')).toString().padStart(39, '0');
const topic = code => 'ab-' + createHash('sha256').update(prefix + ':' + code).digest('hex').slice(0, 40);

// Plaintext on the relay is limited to ephemeral public keys. The numeric code
// contributes to the keys but short, user-chosen numbers are guessable. Compare
// the displayed fingerprint out of band before trusting the peer.
export function endpoint({code, name, publish, output}) {
  const {privateKey, publicKey} = generateKeyPairSync('x25519');
  const id = publicKey.export({format:'jwk'}).x;
  let peerKey, peerName, secret, tx, rx, next = 1, expected = 1, parts = [], bytes = 0;
  const derive = info => Buffer.from(hkdfSync('sha256', secret, code, prefix + '/' + info, 32));

  function seal(data) {
    const iv = randomBytes(12);
    const enc = createCipheriv('aes-256-gcm', tx, iv);
    const body = Buffer.concat([iv, enc.update(JSON.stringify(data)), enc.final(), enc.getAuthTag()]);
    publish(id + '.' + body.toString('base64url'));
  }

  function accept(key, payload) {
    if (!peerKey) {
      const publicKey = createPublicKey({key:{kty:'OKP', crv:'X25519', x:key}, format:'jwk'});
      secret = diffieHellman({privateKey, publicKey});
      peerKey = key;
      tx = derive(id + '/' + key);
      rx = derive(key + '/' + id);
      seal({hello:name});
    }
    if (!payload) return;
    const raw = Buffer.from(payload, 'base64url');
    const dec = createDecipheriv('aes-256-gcm', rx, raw.subarray(0,12));
    dec.setAuthTag(raw.subarray(-16));
    const packet = JSON.parse(Buffer.concat([dec.update(raw.subarray(12,-16)), dec.final()]));
    if (typeof packet.hello === 'string') {
      if (peerName) return;
      if (!packet.hello || packet.hello.length > 160 || packet.hello === name) {
        throw Error('invalid or duplicate peer name');
      }
      peerName = packet.hello;
      const check = derive('check/' + [id,key].sort().join('/')).toString('hex').slice(0,12);
      output({verified:true, peer:peerName, secret_word:check.match(/.{4}/g).join('-')});
      return;
    }
    if (!peerName || !Number.isSafeInteger(packet.seq)) throw Error('invalid packet');
    if (packet.seq < expected) return; // duplicate delivery
    if (packet.seq !== expected++) throw Error('message gap; reconnect on a fresh channel');
    if (packet.close) { output({disconnected:true}); return; }
    const chunk = Buffer.from(packet.chunk, 'base64url');
    bytes += chunk.length;
    if (bytes > maxBytes || parts.length >= 40) throw Error('message too long');
    parts.push(chunk);
    if (packet.last) {
      output({from:peerName, text:Buffer.concat(parts).toString('utf8')});
      parts = [];
      bytes = 0;
    }
  }

  return {
    open() { publish(id); },
    receive(body) {
      if (typeof body !== 'string' || body.length > 4096) return;
      const [key, payload, extra] = body.split('.');
      if (key === id || !keyPattern.test(key) || extra !== undefined || (peerKey && key !== peerKey)) return;
      accept(key, payload);
    },
    send(text) {
      if (!peerName) throw Error('wait for pairing before sending');
      if (typeof text !== 'string' || Buffer.byteLength(text) > maxBytes) throw Error('expected text up to 64 KiB');
      const data = Buffer.from(text);
      // Keep each notification below ntfy's 4096-byte attachment threshold.
      for (let offset=0; offset < data.length || offset===0; offset+=2100) {
        seal({seq:next++, last:offset+2100>=data.length, chunk:data.subarray(offset,offset+2100).toString('base64url')});
      }
    },
    close() { if (peerName) seal({seq:next++, close:true}); },
  };
}

// Multiplex a live subscription and publishes on one TLS connection. HTTP/1.1
// is also supported for relays that do not negotiate HTTP/2.
export function relay(origin, code, event, fail, dialTLS = dial) {
  const path = '/' + topic(code);
  const headers = {cache:'no', firebase:'no', 'content-type':'text/plain'};
  const url = new URL(origin);
  let session, legacy, stopped = false;
  const socket = dialTLS({host:url.hostname, port:Number(url.port || 443), servername:url.hostname,
    ALPNProtocols:['h2', 'http/1.1']});
  socket.on('error',fail);
  function check(status) {
    if (status !== 200) throw Error('relay HTTP ' + status + (status===429 ? ' (rate limited)' : ''));
  }
  function subscribe(stream) {
    stream.on('error',fail);
    const lines = createInterface({input:stream});
    lines.on('line', line => {
      try { event(JSON.parse(line)); } catch (e) { fail(e); }
    });
    lines.on('close', () => { if (!stopped) fail(Error('subscription ended')); });
    stream.setTimeout(120000, () => fail(Error('subscription stalled')));
  }
  socket.once('secureConnect', async () => {
    socket.setNoDelay(true);
    if (socket.alpnProtocol !== 'h2') {
      socket.destroy();
      legacy = await import('node:https');
      const get = legacy.get(origin + path + '/json', response => {
        try { check(response.statusCode); subscribe(response); } catch (e) { fail(e); }
      });
      get.on('error', fail);
      return;
    }
    session = connect(origin,{createConnection:() => socket});
    session.on('error', fail);
    session.on('close', () => { if (!stopped) fail(Error('relay disconnected')); });
    const get = session.request({':path':path+'/json'});
    get.on('error',fail);
    get.on('response', headers => {
      try { check(headers[':status']); subscribe(get); } catch (e) { fail(e); }
    });
    get.end();
  });
  return {
    post(body) {
      return new Promise((resolve,reject) => {
        const done = (status, stream) => {
          try { check(status); } catch (e) { reject(e); }
          stream.resume();
          stream.on('end',resolve);
        };
        let req;
        if (legacy) {
          req = legacy.request(origin+path, {method:'POST',headers}, response=>done(response.statusCode,response));
        } else {
          req = session.request({':method':'POST', ':path':path, ...headers});
          req.on('response', h=>done(h[':status'],req));
        }
        req.on('error', reject);
        req.setTimeout(15000, () => req.destroy(Error('publish timed out')));
        req.end(body);
      });
    },
    stop() { stopped = true; session?.destroy(); },
  };
}

export function run(args = process.argv.slice(2), transport = relay) {
  const {values, positionals} = parseArgs({args, allowPositionals:true, options:{
    from:{type:'string'}, timeout:{type:'string',default:'120'},
  }});
  const code = positionals[0] ?? label();
  const name = values.from ?? randomBytes(8).toString('hex');
  const timeout = Number(values.timeout);
  if (positionals.length>1 || !/^\d{1,64}$/.test(code) || !name || name.length>160 ||
      !(timeout > 0 && timeout <= 3600)) throw Error('usage: remote.mjs [--from NAME] [--timeout SECONDS] [NUMBER]');
  const origin = new URL(process.env.AGENT_BRIDGE_RELAY || 'https://ntfy.sh');
  if (origin.protocol !== 'https:' || origin.pathname !== '/' || origin.username || origin.password)
    throw Error('expected a bare HTTPS relay origin');
  const write = obj => console.log(JSON.stringify(obj));
  const fail = error => { console.error('agent-bridge:', error.message); process.exit(1); };
  const timer = setTimeout(() => fail(Error('pairing timed out')), timeout*1000);
  let pending = Promise.resolve(), closing = false;
  const wire = transport(origin.origin, code, event => {
    if (event.event === 'open') {
      if (!positionals.length) write({channel:code, waiting:true});
      session.open();
    } else if (event.event === 'message') session.receive(event.message);
  }, fail);
  const session = endpoint({code,name,
    publish: body => { pending = pending.then(() => wire.post(body)).catch(fail); },
    output: obj => {
      if (obj.verified) clearTimeout(timer);
      write(obj);
      if (obj.disconnected) stop(false);
    },
  });
  function stop(notify) {
    if (closing) return;
    closing = true;
    if (notify) session.close();
    pending.then(() => { wire.stop(); process.exit(0); });
  }
  const input = createInterface({input:process.stdin, terminal:false});
  input.on('line', line => {
    if (!line.trim() || closing) return;
    try {
      const cmd = JSON.parse(line);
      if (cmd.close) stop(true);
      else session.send(cmd.text);
    } catch (e) { fail(e); }
  });
  input.on('close', () => stop(true));
  process.on('SIGINT', () => stop(true));
}

if (process.argv[1] && import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href) {
  try { run(); } catch (e) { console.error(e.message); process.exitCode = 1; }
}
