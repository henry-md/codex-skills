"""Timed adapter for two interactive chat agents on the same machine.

Run in two distinct PTYs, one for each role. Only benchmark traffic belongs here.
A shared new directory holds the two JSONL traces. Use 'report' to validate.
"""
import argparse
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import termios
from time import monotonic_ns

from bench import COUNT, HI, prompt, stats


def session(args):
    who = args.role
    other = 'B' if who == 'A' else 'A'
    root = args.directory.resolve()
    root.mkdir(mode=0o700, exist_ok=True)
    env = dict(os.environ, AGENT_BRIDGE_DIR=str(root))
    with (root / (who+'.jsonl')).open('x', buffering=1) as trace:
        def record(event, text='', stamp=None):
            trace.write(json.dumps(dict(ns=stamp or monotonic_ns(), event=event, text=text))+'\n')

        record('start', args.model)
        cmd = ['bash',args.binary] if args.binary.name=='local' else [args.binary]
        p = subprocess.Popen([*cmd, '--from', who, '101'], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, env=env, bufsize=0)
        try:
            def receive():
                if not select.select([p.stdout], [], [], 180)[0]:
                    raise TimeoutError('no response')
                line = p.stdout.readline()
                if not line:
                    raise RuntimeError('unexpected disconnect')
                return json.loads(line)

            pair = receive()
            if not pair.get('verified') or pair['peer']!=other:
                raise RuntimeError('pair failed')
            record('pair', pair['secret_word'])
            print('paired', pair['secret_word'], flush=True)
            for task, answers in [('hi', HI), ('count', COUNT)]:
                previous = None
                for n, expected in enumerate(answers):
                    if who == 'AB'[n%2]:
                        print('YOUR TURN:', prompt(task, who, previous), flush=True)
                        while True:
                            if not select.select([0], [], [], 180)[0]:
                                raise TimeoutError('no agent response')
                            raw = sys.stdin.readline()
                            if not raw:
                                raise EOFError('stdin closed')
                            text = raw.strip()
                            stamp = monotonic_ns()
                            if text:
                                break
                        if text != expected:
                            record('error', text)
                            raise ValueError(f'wrong response: {text!r}')
                        p.stdin.write((json.dumps({'text':text})+'\n').encode())
                        record('send', text, stamp)
                    else:
                        obj = receive()
                        stamp = monotonic_ns()
                        if obj.get('from') != other or obj.get('text') != expected:
                            raise ValueError(f'wrong delivery: {obj!r}')
                        previous = obj['text']
                        record('receive', previous, stamp)
                        print('RECEIVED:', previous, flush=True)
            print('DONE', flush=True)
        finally:
            p.stdin.close()
            try:
                p.wait(timeout=2)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()


def report(directory):
    a, b = [[json.loads(line) for line in (directory/(who+'.jsonl')).read_text().splitlines()]
            for who in 'AB']
    if not (len(a)==len(b)==14 and a[1]['text']==b[1]['text'] and a[0]['text']==b[0]['text']):
        raise ValueError('incomplete run, model mismatch, or wrong pair')
    start = max(a[0]['ns'], b[0]['ns'])
    paired = max(a[1]['ns'], b[1]['ns'])
    report = dict(model=a[0]['text'], peer_start_gap_ms=abs(a[0]['ns']-b[0]['ns'])/1e6,
                  setup_from_later_start_ms=(paired-start)/1e6)
    final = start
    for name, expected, offset in [('hi',HI,2),('count',COUNT,4)]:
        begin = final
        steps = []
        for i, word in enumerate(expected):
            tx,rx = (a,b) if i%2==0 else (b,a)
            sent,got = tx[i+offset],rx[i+offset]
            if (sent['event'],got['event'],sent['text'],got['text'])!=('send','receive',word,word):
                raise ValueError('unexpected transcript')
            if not final <= sent['ns'] <= got['ns']:
                raise ValueError('out of order')
            final = got['ns']
            steps.append(dict(sender='AB'[i%2], text=word, delivery_ms=(final-sent['ns'])/1e6))
        report[name] = dict(wall_ms=(final-begin)/1e6, delivery_sum_ms=sum(s['delivery_ms'] for s in steps),
                            delivery_ms=stats(s['delivery_ms'] for s in steps), steps=steps)
    print(json.dumps(report,indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('role',choices=['A','B','report'])
    parser.add_argument('directory',type=Path)
    parser.add_argument('--binary',type=Path,default=Path(__file__).resolve().parents[1]/'scripts/local')
    parser.add_argument('--model')
    args = parser.parse_args()
    if args.role=='report':
        report(args.directory)
    else:
        if not args.model:
            parser.error('name the actual model with --model')
        saved = termios.tcgetattr(0)
        quiet = saved.copy()
        quiet[3] &= ~termios.ECHO
        termios.tcsetattr(0,termios.TCSANOW,quiet)
        try:
            session(args)
        finally:
            termios.tcsetattr(0,termios.TCSANOW,saved)
