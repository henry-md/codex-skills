// Bounded alternating turns over the same ordered chat stream. Ordinary
// conversational text stays independent. Only a local command can specify
// replies. In live mode arithmetic progressions need no per-turn inference.
import {randomBytes} from 'node:crypto';
const prefix = '\u001eagent-bridge/turn/1 ';
// Escape reserved control characters on ordinary text in both directions.
export const escapeChat = text => text.startsWith('\u001e') ? '\u001e'+text : text;
const valid = x => typeof x === 'string' && x.length > 0 && x.length <= 512;
const list = xs => Array.isArray(xs) && xs.length > 0 && xs.length <= 64 &&
  xs.every(x => valid(x) || Number.isSafeInteger(x));
function progression(a,b) {
  if (!Number.isSafeInteger(a) || !Number.isSafeInteger(b) || a===b || Math.abs(a-b)>31) return;
  return {start:a,stop:b,step:Math.sign(b-a),total:Math.abs(b-a)+1};
}

export function alternating(send, show, ttl=60000, {acceptRange=false, remote=()=>false}={}) {
  let state, timer, reminder, lastRemote = -Infinity;
  function end(reason) {
    clearTimeout(reminder);
    clearTimeout(timer);
    const old=state;
    state=undefined;
    if (old && reason) show({stopped:reason, transcript:old.lines});
  }
  const wire = frame => send(prefix+JSON.stringify(frame));
  function cancel(reason) {
    const old=state;
    end(reason);
    if (old) wire({id:old.id,cancel:true});
  }
  function arm() {
    clearTimeout(timer);
    timer=setTimeout(()=>cancel('No reply before timeout'), ttl);
    timer.unref();
  }
  function finish(s) {
    end();
    show({completed:true,started_by:s.local?'local':'peer',mode:s.range?'numeric':'planned',transcript:s.lines,
      elapsed_ms:Number(process.hrtime.bigint()-s.started)/1e6});
  }
  function put() {
    const s=state, i=s.lines.length;
    const line=s.range ? String(i ? Number(s.lines[i-1])+s.step : s.start) : s.mine.shift();
    const frame={id:s.id,i,line};
    if (!i) {
      if (s.range) frame.until=s.stop;
      else Object.assign(frame,{task:s.task,pairs:s.total/2});
    }
    process.emit('bridge:step','send',line,s.range?'numeric':'planned');
    s.lines.push(line);
    arm();
    wire(frame);
  }
  function input(command) {
    if (command.cancel===true) {
      if (command.offer!==undefined && command.offer!==state?.offer)
        show({error:'This invitation has expired.'});
      else cancel('Cancelled locally');
      return true;
    }
    if ('lead' in command || 'range' in command) {
      if (state) { show({error:'An exchange is already active.'});return true; }
      const base={local:true,id:randomBytes(12).toString('hex'),lines:[],started:process.hrtime.bigint()};
      if ('range' in command) {
        const r=command.range;
        const seq=Array.isArray(r) && r.length===2 && progression(...r);
        if (!seq) {show({error:'Use two integers for a run of 2–32 numbers.'});return true;}
        state={...base,...seq,range:true};
      } else {
        if (!list(command.lead) || !valid(command.task)) {
          show({error:'Need a task and 1–64 lines to lead.'});return true;
        }
        state={...base,mine:command.lead.map(String),task:command.task,total:command.lead.length*2};
      }
      put();
      return true;
    }
    if ('follow' in command) {
      if (!state?.offer || command.offer!==state.offer || state.mine || state.range || !list(command.follow) || command.follow.length*2!==state.total) {
        show({error:'Use the current invitation’s offer token and requested number of lines.'});
        return true;
      }
      clearTimeout(reminder);
      state.mine=command.follow.map(String);
      put();
      return true;
    }
    return false;
  }
  function incoming(packet) {
    if (typeof packet.text!=='string') return false;
    if (packet.text.startsWith('\u001e\u001e')) {
      show({...packet,text:packet.text.slice(1)});
      return true;
    }
    if (!packet.text.startsWith(prefix)) return false;
    let f;
    try { f=JSON.parse(packet.text.slice(prefix.length)); } catch { return false; }
    if (!f || typeof f.id!=='string' || !/^[a-f0-9]{24}$/.test(f.id)) return false;
    if (f.i===0 && valid(f.line)) {
      if (state) {
        wire({id:f.id,cancel:true,reason:'busy'});
        show({declined:'busy'});
        return true;
      }
      const started=process.hrtime.bigint();
      if ('until' in f) {
        const seq=progression(Number(f.line), f.until);
        const reason=!acceptRange?'unsupported':!seq || String(seq.start)!==f.line?'invalid':
          remote() && performance.now()-lastRemote<30000?'cooldown':null;
        if (reason) {
          wire({id:f.id,cancel:true,reason});
          if (reason==='cooldown') show({declined:reason});

          return true;
        }
        if (remote()) lastRemote=performance.now();
        process.emit('bridge:step','receive',f.line,'numeric');
        state={...seq,started,id:f.id,range:true,lines:[f.line]};
        put();
        return true;
      }
      if (!valid(f.task) || !Number.isInteger(f.pairs) || f.pairs<1 || f.pairs>64) return false;
      process.emit('bridge:step','receive',f.line,'planned');
      state={id:f.id,total:f.pairs*2,lines:[f.line],started,offer:randomBytes(8).toString('hex')};
      arm();
      const invite={from:packet.from, offer:state.offer, invitation:f.task, text:f.line, repliesNeeded:f.pairs,
        yourTurns:'2, 4, ... (even positions)', options:['follow','cancel']};
      show(invite);
      if (state?.id===f.id && !state.mine) {
        reminder=setTimeout(()=>{
          if (state?.id===f.id && !state.mine) show({...invite,stillPending:true});
        },4500);
        reminder.unref();
      }
      return true;
    }
    if (!state || state.id!==f.id) return true;
    if (f.cancel===true) {
      end(['cooldown','busy','unsupported','invalid'].includes(f.reason)?f.reason:'Peer declined or cancelled');
      return true;
    }
    const s=state;
    if (f.ack===true && s.lines.length===s.total) {finish(s);return true;}
    if ((!s.mine && !s.range) || !valid(f.line) || f.i!==s.lines.length || f.i>=s.total ||
        (s.range && f.line!==String(Number(s.lines.at(-1))+s.step))) {
      cancel('Unexpected turn');return true;
    }
    process.emit('bridge:step','receive',f.line,s.range?'numeric':'planned');
    s.lines.push(f.line);
    if (s.lines.length===s.total) {
      finish(s);
      wire({id:s.id,ack:true});
    } else put();
    return true;
  }
  return {input,incoming,end};
}
