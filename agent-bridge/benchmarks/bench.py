"""Measure two black-box agent-bridge endpoints. Requires Python 3.9+."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import http.client
import json
from math import ceil
import os
from pathlib import Path
import platform
import secrets
import select
import statistics
import subprocess as sp
import tempfile
import time
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent / 'scripts'
HI = ("Say 'hi'", 'hi')
COUNT = tuple(map(str, range(1, 11)))
TASKS = (('hi', HI), ('count', COUNT))
CLOCK = time.perf_counter_ns


def prompt(task, who, previous):
    if task == 'hi':
        if who == 'A':
            return """Tell the other agent to say hi. Output exactly: Say 'hi'"""
        return previous + '. Reply with only the requested word, lowercase, no punctuation.'
    if previous is None:
        return 'Count to ten with another agent. Start at 1. Output only your first number.'
    return f'The other agent just said {previous}. Output the next integer only, with no punctuation.'


class Agent:
    """One independent chat client per endpoint. Calls never overlap."""
    def __init__(self, args, stack):
        self.model = args.model
        self.connection = None
        if self.model != 'replay':
            url = urlsplit(args.url)
            if url.scheme not in ('http', 'https') or not url.hostname:
                raise ValueError('expected an http(s) chat completions URL')
            cls = http.client.HTTPSConnection if url.scheme == 'https' else http.client.HTTPConnection
            self.connection = cls(url.hostname, url.port, timeout=90)
            stack.callback(self.connection.close)
            self.path = url.path or '/v1/chat/completions'
            self.headers = {'Content-Type': 'application/json'}
            if url.scheme == 'https' and os.environ.get('BRIDGE_BENCH_API_KEY'):
                self.headers['Authorization'] = 'Bearer ' + os.environ['BRIDGE_BENCH_API_KEY']

    def generate(self, instruction):
        body = json.dumps(dict(model=self.model, temperature=0, max_tokens=12, stream=False,
                               messages=[{'role': 'user', 'content': instruction}]))
        start = CLOCK()
        self.connection.request('POST', self.path, body, self.headers)
        response = self.connection.getresponse()
        raw = response.read()
        duration = CLOCK() - start
        if response.status != 200:
            raise RuntimeError(f'model HTTP {response.status}: {raw[:200]!r}')
        return json.loads(raw)['choices'][0]['message']['content'].strip(), duration


class Mailbox:
    def __init__(self, root, channel, stack, args):
        self.base = ['node', '--import', str(HERE / 'mailbox.mjs'), str(SCRIPTS / 'ghmail.mjs')]
        self.channel = channel
        self.env = dict(os.environ, HOME=root, GH_TOKEN='offline', BENCH_DIR=root)
        Path(root, 'comments').touch()
        self.pool = stack.enter_context(ThreadPoolExecutor(max_workers=2))

    def call(self, who, command, *extra):
        return json.loads(sp.check_output([*self.base, command, '--from', who, '--channel',
               self.channel, '--timeout', '5', *extra], env=self.env, timeout=8))

    def pair(self):
        return list(self.pool.map(lambda who: self.call(who, 'pair'), 'AB'))

    def deliver(self, i, text):
        pending = self.pool.submit(self.call, 'AB'[1-i], 'watch')
        sent = self.call('AB'[i], 'send', '--text', text)
        messages = pending.result()['messages']
        if not sent['sent'] or len(messages) != 1:
            raise AssertionError('send/watch failed')
        return messages[0]


class Stream:
    def __init__(self, root, channel, stack, args):
        self.root, self.channel, self.stack, self.args = root, channel, stack, args
        self.procs = []

    def launch(self, who):
        env = dict(os.environ, AGENT_BRIDGE_DIR=self.root)
        fds = ()
        if self.args.transport == 'remote-offline':
            rx, tx = self.ends[who]
            fds = (rx,tx)
            env.update(BENCH_RX=str(rx), BENCH_TX=str(tx))
            cmd = ['node', HERE/'relay.mjs']
        elif self.args.transport == 'remote':
            cmd = ['node', SCRIPTS/'remote.mjs']
        else:
            cmd = ['bash',self.args.binary] if self.args.binary.name=='local' else [self.args.binary]
        return sp.Popen([*cmd,'--from',who,self.channel], env=env, pass_fds=fds,
                        cwd=self.root, stdin=sp.PIPE, stdout=sp.PIPE)

    def close(self):
        for p in self.procs:
            p.stdin.close()
        for p in self.procs:
            try:
                p.wait(timeout=1)
            except sp.TimeoutExpired:
                p.kill()
                p.wait()
            p.stdout.close()

    def read(self, i):
        output = self.procs[i].stdout
        if not select.select([output], [], [], 30 if self.args.transport=='remote' else 5)[0]:
            raise TimeoutError('bridge did not reply')
        data = output.readline()
        if not data:
            raise RuntimeError('unexpected bridge EOF')
        return json.loads(data)

    def pair(self):
        self.stack.callback(self.close)
        with ExitStack() as fds:
            if self.args.transport == 'remote-offline':
                a, b = os.pipe(), os.pipe()
                for fd in (*a,*b):
                    fds.callback(os.close,fd)
                self.ends = {'A': (a[0],b[1]), 'B': (b[0],a[1])}
            for who in 'AB':
                self.procs.append(self.launch(who))
        return [self.read(0), self.read(1)]

    def deliver(self, i, text):
        self.procs[i].stdin.write((json.dumps({'text':text}) + '\n').encode())
        self.procs[i].stdin.flush()
        return self.read(1-i)


def trial(args, transport, agents, number):
    with ExitStack() as stack:
        root = stack.enter_context(tempfile.TemporaryDirectory())
        channel = str(secrets.randbits(128))
        bridge = transport(root, channel, stack, args)
        start = CLOCK()
        a, b = bridge.pair()
        if not (a['verified'] and b['verified'] and a['peer']=='B' and b['peer']=='A'
                and a['secret_word'] and a['secret_word']==b['secret_word']):
            raise AssertionError('invalid pair')
        paired = CLOCK()
        result = dict(trial=number, setup_ms=(paired-start)/1e6)
        for task, answers in TASKS:
            if task == 'count':
                start = CLOCK()  # reuse exactly the connection that delivered hi
            previous = None
            steps = []
            for n, expected in enumerate(answers):
                i = n % 2
                who = 'AB'[i]
                instruction = prompt(task, who, previous)
                if args.model == 'replay':
                    text, model_ns = expected, 0
                else:
                    text, model_ns = agents[i].generate(instruction)
                if text != expected:
                    raise AssertionError(f'{task} turn {who}: expected {expected!r}, got {text!r}')
                send = CLOCK()
                incoming = bridge.deliver(i, text)
                received = CLOCK()
                if incoming['from'] != who or incoming['text'] != text:
                    raise AssertionError('wrong sender, order or text')
                previous = incoming['text']
                steps.append(dict(sender=who, text=previous, model_ms=model_ns/1e6,
                                  delivery_ms=(received-send)/1e6))
            wall = (CLOCK()-start)/1e6
            model = sum(s['model_ms'] for s in steps)
            result[task] = dict(wall_ms=wall, model_ms=model, overhead_ms=wall-model, steps=steps)
        return result


def stats(values):
    values = sorted(values)
    return {name:round(x, 5) for name,x in [('min', values[0]), ('p50', statistics.median(values)),
            ('p95', values[ceil(.95*len(values))-1]), ('max', values[-1])]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', default='qwen2.5:0.5b', help='model ID or replay for transport only')
    parser.add_argument('--url', default='http://127.0.0.1:11434/v1/chat/completions')
    parser.add_argument('--transport', default='stream', choices=['mailbox-offline','stream','remote-offline','remote'])
    parser.add_argument('--runs', type=int, default=5)
    parser.add_argument('--binary', type=Path, default=SCRIPTS/'local')
    parser.add_argument('--out', type=Path)
    args = parser.parse_args()
    args.binary = args.binary.resolve()
    if args.transport == 'remote' and args.runs > 1 and not os.getenv('AGENT_BRIDGE_RELAY'):
        parser.error('use --runs 1 on the shared public service')
    if args.runs < 1:
        parser.error('--runs must be positive')
    with ExitStack() as stack:
        agents = [Agent(args, stack) for _ in 'AB']
        cls = Mailbox if args.transport=='mailbox-offline' else Stream
        runs = [trial(args, cls, agents, n+1) for n in range(args.runs)]
    summary = {'setup_ms': stats(r['setup_ms'] for r in runs)}
    for name, _ in TASKS:
        for key in ('wall_ms', 'model_ms', 'overhead_ms'):
            summary[name+'_'+key] = stats(r[name][key] for r in runs)
        summary[name+'_delivery_ms'] = stats(s['delivery_ms'] for r in runs for s in r[name]['steps'])
    log = dict(transport=args.transport, model=args.model, runs=args.runs, python=platform.python_version(),
               platform=platform.system()+' '+platform.machine(), summary=summary)
    print(json.dumps(log, indent=2))
    if args.out:
        args.out.write_text(json.dumps(dict(log, trials=runs),indent=2)+'\n')


if __name__=='__main__':
    main()
