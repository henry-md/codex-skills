"""Validate an opt-in, two-chat trace against the controller's timestamps (epoch ms)."""
import argparse
import hashlib
import json
from pathlib import Path
from tempfile import gettempdir
from bench import HI, COUNT


def result(number, first, second, shown, word):
    if not number.isdecimal():
        raise ValueError('expected a decimal channel')
    files = list(Path(gettempdir()).glob(f'bridge-{number}-*.jsonl'))
    if len(files) != 2:
        raise ValueError(f'expected exactly two endpoints, got {len(files)}')
    sides = [[json.loads(row) for row in path.read_text().splitlines()] for path in files]
    digest = hashlib.sha256(word.encode()).hexdigest()
    for side in sides:
        if (len(side) != 14 or [e['event'] for e in side[:2]] != ['start','pair']
                or side[1]['text'] != digest):
            raise ValueError('incomplete, retried or wrong key')
    if sides[0][2]['event'] != 'send':
        sides.reverse()
    paired = max(s[1]['ms'] for s in sides)
    last = max(int(s[1]['ns']) for s in sides)
    if not first <= second <= paired <= shown <= sides[0][2]['ms']:
        raise ValueError('both keys must be shown before chat traffic')
    steps = []
    for i, expected in enumerate(HI+COUNT):
        sent, received = sides[i%2][2+i], sides[1-i%2][2+i]
        if (sent['event'],received['event'],sent.get('text'),received.get('text')) != (
                'send','receive',expected,expected):
            raise ValueError(f'bad delivery {i+1}, expected {expected!r}')
        if any(entry.get('source','chat') != 'chat' for entry in (sent,received)):
            raise ValueError('The live benchmark requires individually generated messages.')
        tx, rx = int(sent['ns']), int(received['ns'])
        if not last <= tx <= rx:
            raise ValueError('out of order')
        steps.append(dict(sender='AB'[i%2], text=expected, at_ms=received['ms']-first,
                          delivery_ms=round((rx-tx)/1e6,4)))
        last = rx
    hi, end = sides[0][3]['ms'], sides[0][-1]['ms']
    return dict(start_gap_ms=second-first, pair_from_second_ms=paired-second,
                both_keys_from_second_ms=shown-second, keys_to_first_send_ms=sides[0][2]['ms']-shown,
                hi_from_second_ms=hi-second, count_ms=end-hi,
                total_from_first_ms=end-first, total_from_second_ms=end-second,
                delivery_sum_ms=round(sum(s['delivery_ms'] for s in steps),4), steps=steps)


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('number')
    for param in ['first','second','shown']:
        p.add_argument(param, type=int)
    p.add_argument('word', help='observed matching word on the two synthetic chats')
    opts = p.parse_args()
    print(json.dumps(result(**vars(opts)), indent=2))
