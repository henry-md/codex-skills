// Offline fixture for the unmodified ghmail.mjs CLI. No credentials or network.
// A single isolated channel, immediate consistency, no server latency or ETags.
import { appendFileSync, readFileSync } from 'node:fs';
import { join } from 'node:path';

if (process.env.GH_TOKEN !== 'offline' || !process.env.BENCH_DIR ||
    process.env.BENCH_DIR !== process.env.HOME) throw Error('only for bench.py');
const file = join(process.env.BENCH_DIR, 'comments');
globalThis.fetch = async (url, init) => {
  const {pathname: path, searchParams: params} = new URL(url);
  const json = data => ({ok: true, status: 200, headers: new Map(), json: async () => data});
  if (path.endsWith('/issues')) return json([{title: 'mailbox', number: 1}]);
  if (!path.endsWith('/issues/1/comments')) throw Error('unexpected request');
  if (init.method === 'POST') {
    appendFileSync(file, init.body + '\n');
    return json({id: readFileSync(file, 'utf8').trim().split('\n').length});
  }
  const comments = readFileSync(file, 'utf8').trim().split('\n').filter(Boolean);
  return json(comments.map((line,i) => ({ ...JSON.parse(line), id:i+1, created_at:params.get('since') })));
};
