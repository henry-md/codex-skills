"""Time two cold Codex CLI chats through their first matching sync words."""
import argparse
import json
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Timer, Barrier
from full import result

SKILL = Path(__file__).resolve().parents[1] / 'SKILL.md'
CODEX = shutil.which('codex') or '/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex'
WORD = re.compile(r'Secret word:\s*([a-z]+-[a-z]+-[a-f0-9]{6}|[a-f0-9]{4}(?:-[a-f0-9]{4}){2})')
clock = time.perf_counter


ROLES = (
    "As A, send exactly `Say 'hi'`. Wait for `hi`. Send 1, alternate adding 1 until receiving 10, then close.",
    "As B, wait for `Say 'hi'`. Reply `hi`. Wait for 1, alternate adding 1 until sending 10. Let A close.",
)


def chat(args, cwd, prompt, both):
    # Neither stdout from a tool nor a printed copy of the prompt counts.
    command = [args.codex, 'exec', '--json', '--ephemeral', '--skip-git-repo-check',
               '--model', args.model, '--effort', 'low', '--sandbox', 'workspace-write', prompt]
    start = clock()
    epoch = time.time_ns() // 1_000_000
    proc = subprocess.Popen(command, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            text=True)
    events, key = [], None
    deadline = Timer(240, proc.kill)
    deadline.start()
    try:
        for line in proc.stdout:
            at = clock()
            event = json.loads(line)
            item = event.get('item') or {}
            if event['type'] == 'turn.failed':
                raise RuntimeError(event.get('error', {}).get('message', 'Codex turn failed'))
            if event['type'] != 'item.completed':
                continue
            kind = item.get('type')
            events.append([kind, round(at-start, 3)])
            if kind == 'agent_message':
                text = item.get('text', '').strip().replace('**', '').replace('`', '')
                match = WORD.fullmatch(text)
                if match and key is None:
                    key = (epoch, time.time_ns() // 1_000_000, match[1], events)
                    if not args.full:
                        both.wait(timeout=45)
                        return key
        if proc.wait() == 0 and key:
            return key
        raise RuntimeError(f'No valid assistant word (exit {proc.wait()}, events {events})')
    finally:
        deadline.cancel()
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        proc.stdout.close()


def trial(args):
    number = str(secrets.randbits(96))
    prompt = f'$agent-bridge {number}'
    if not args.installed:
        prompt += f'\nUse only the version at {SKILL}. Read it now.'
    with tempfile.TemporaryDirectory() as temp, ThreadPoolExecutor(max_workers=2) as pool:
        dirs = [Path(temp, name) for name in 'AB']
        for directory in dirs:
            directory.mkdir()
        prompts = [prompt, prompt]
        if args.full:
            for i, role in enumerate(ROLES):
                prompts[i] += (
                    f"\nAdd --import {(SKILL.parent/'benchmarks/trace.mjs').as_uri()} after node in the pairing command."
                    " Show the key immediately as a standalone assistant message. Then continue on that session. "
                    + role + " Choose each reply yourself after receiving the previous message, one tool call per reply. Continue through 10 before ending the turn. "
                    "Use ordinary text for every message. No range, planned or batched replies.")
        both = Barrier(2)
        a, b = list(pool.map(lambda d, p: chat(args, d, p, both), dirs, prompts))
    if a[2] != b[2]:
        raise RuntimeError('The two chats displayed different words')
    end = max(a[1], b[1])
    summary = dict(model=args.model, effort='low', installed=args.installed, matched=True,
                from_first_s=(end-min(a[0], b[0]))/1000,
                from_second_s=(end-max(a[0], b[0]))/1000,
                events_A=a[3], events_B=b[3])
    if args.full:
        summary['transcript'] = result(number, min(a[0], b[0]), max(a[0], b[0]), end, a[2])
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', default='gpt-6-luna')
    parser.add_argument('--codex', default=CODEX)
    parser.add_argument('--installed', action='store_true', help='time the bare prompt using your installed copy')
    parser.add_argument('--full', action='store_true', help='require both keys, exact hi and ten alternating deliveries')
    parser.add_argument('--runs', type=int, default=1)
    args = parser.parse_args()
    for _ in range(args.runs):
        print(json.dumps(trial(args)), flush=True)
