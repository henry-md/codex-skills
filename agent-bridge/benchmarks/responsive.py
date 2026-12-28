"""Validate two real traces or benchmark automatic turn delivery across two processes."""
import argparse
from contextlib import ExitStack
from hashlib import sha256
import json
from pathlib import Path
import os
import select
from secrets import randbits
import subprocess as sp
import tempfile
from time import perf_counter_ns
from bench import stats

SCRIPTS = Path(__file__).resolve().parents[1]/'scripts'


def traces(channel, word):
    if not channel.isdecimal():
        raise ValueError('Use the synthetic channel number')
    files = list(Path(tempfile.gettempdir()).glob(f'bridge-{channel}-*.jsonl'))
    if len(files) != 2:
        raise ValueError(f'Expected two instrumented sessions, got {len(files)}')
    a, b = [[json.loads(row) for row in p.read_text().splitlines()] for p in files]
    if len(a) != len(b) or len(a) < 3:
        raise ValueError('incomplete or unpaired recordings')
    if a[2]['event'] != 'send':
        a,b = b,a
    digest = sha256(word.encode()).hexdigest()
    for side in [a,b]:
        if side[0]['event'] != 'start' or side[1]['event'] != 'pair' or side[1]['text'] != digest:
            raise ValueError('wrong word or missing pair')
    start = max(int(s[1]['ns']) for s in [a,b])
    events = []
    last = start
    for i, (x,y) in enumerate(zip(a[2:],b[2:])):
        sender = 'A' if x['event'] == 'send' else 'B'
        tx, rx = (x,y) if sender=='A' else (y,x)
        t,r = int(tx['ns']), int(rx['ns'])
        if (tx['event'],rx['event']) != ('send','receive') or tx['text']!=rx['text'] or not last<=t<=r:
            raise ValueError(f'turn {i+1} lost, duplicated or out of order')
        if tx.get('source')!=rx.get('source'):
            raise ValueError('send and receive sources differ')
        events.append(dict(source=tx.get('source','legacy'),sender=sender, text=tx['text'], send_ms=(t-start)/1e6,
                           receive_ms=(r-start)/1e6))
        last = r
    return events


def verify(steps, first, expected, sender, source=None):
    seq=steps[first:first+len(expected)]
    if len(seq)!=len(expected):
        raise ValueError('short transcript')
    for i, value in enumerate(expected):
        if source and seq[i]['source'] != source:
            raise ValueError(f'wrong mode at {first+i+1}')
        if seq[i]['text']!=str(value) or seq[i]['sender']!='AB'[('AB'.index(sender)+i)%2]:
            raise ValueError(f'wrong sender or text at {first+i+1}')
    return round(seq[-1]['receive_ms']-seq[0]['send_ms'],4)


def replay(n):
    def send(p,obj):
        p.stdin.write((json.dumps(obj)+'\n').encode())
        p.stdin.flush()
    def read(p):
        if not select.select([p.stdout],[],[],5)[0]:
            raise TimeoutError('chat failed to respond')
        return json.loads(p.stdout.readline())
    def close(p):
        if p.poll() is None:
            p.terminate()
        p.communicate(timeout=3)
    if n<1:
        raise ValueError('Need at least one exchange')
    with ExitStack() as stack:
        path=stack.enter_context(tempfile.TemporaryDirectory())
        channel=str(randbits(96))
        env=dict(os.environ,AGENT_BRIDGE_DIR=path)
        pair=[]
        for who in 'AB':
            wd=Path(path)/who
            wd.mkdir()
            p=sp.Popen(['node',SCRIPTS/'connect.mjs','--live','local',channel],
                       cwd=wd,env=env,stdin=sp.PIPE,stdout=sp.PIPE)
            stack.callback(close,p)
            pair.append(p)
        a,b=map(read,pair)
        assert a['verified'] and b['verified'] and a['secret_word']==b['secret_word']
        times=[]
        for i in range(n):
            one,two=pair[::1 if not i%2 else -1]
            start=perf_counter_ns()
            send(one,{'range':[1,10]})
            end1=read(one)
            end2=read(two)
            times.append((perf_counter_ns()-start)/1e6)
            for result, starter in [(end1,'local'),(end2,'peer')]:
                assert result['completed'] and result['mode']=='numeric'
                assert result['started_by']==starter
                assert result['transcript']==list(map(str,range(1,11)))
            send(two,{'text':f'side message {i}'})
            assert read(one)['text']==f'side message {i}'
        send(pair[0],{'close':True})
        assert read(pair[1])['disconnected']
        for p in pair:
            assert p.wait(timeout=3)==0
        return {'mode':'automatic, two local processes, no model', 'n':n, 'both_done_ms':stats(times)}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runs',type=int,default=100)
    parser.add_argument('--trace',nargs=2,metavar=('CHANNEL','WORD'))
    parser.add_argument('--suite',action='store_true',
                        help='require A 1–10, B hi, B 5–14 on the same connection')
    args=parser.parse_args()
    if args.trace:
        steps=traces(*args.trace)
        data={'count_ms':verify(steps,0,range(1,11),'A','numeric'),'events':steps}
        if args.suite:
            if len(steps)!=22:
                raise ValueError('expected exactly 22 deliveries')
            data['hi_ms']=verify(steps,10,["Say 'hi'",'hi'],'B','chat')
            data['reverse_ms']=verify(steps,12,range(5,15),'B','numeric')
    else:
        data=replay(args.runs)
    print(json.dumps(data,indent=2))
