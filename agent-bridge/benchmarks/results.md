# Agent Bridge benchmarks

Measured December 27, 2026. Each trial checks sender, message order, exact contents, and the shared pairing word. Both agents use the same transport. The relay never generates an answer.

## What is timed

- **Cold hi** starts immediately before launching both bridge processes. A sends `Say 'hi'` and B replies `hi`. The timer stops when A receives the reply. Pairing is included. One-time installation and compilation are separate.
- **Warm count** starts on that established connection. A sends 1, B sends 2, then they alternate until A has received 10. All ten deliveries count, including the last. No messages are pipelined.
- **Model overhead** in bench.py is wall time less the sum of the 2 or 10 non-overlapping HTTP model calls, timed from before the request through reading the full response. The remaining time includes the driver, process setup for hi, JSON, IPC and any relay time. Responses must match exactly after trimming surrounding whitespace. The two clients use independent requests at temperature zero. Each prompt is built from the received text by `prompt()` in bench.py.
- **Replay** skips inference and sends the same fixed transcript. It isolates transport performance. In an interactive chat the host does not expose model-call time, so live.py reports tool-to-tool delivery time separately from the wall clock.

## Two independent computers

[Two hosted Linux runners](https://github.com/henry-md/codex-skills/actions/runs/52202478111) in southcentralus and us-west-2 ran peer.mjs using the default anonymous ntfy.sh relay. Both passed. The bridge processes needed only a shared channel and outbound HTTPS. The test infrastructure supplied the number. No shared storage, login credentials or permanent host were involved in delivery.

| Replay measurement | Time |
|---|---:|
| Setup on B, which started second | 527.2 ms |
| A waiting for B and pairing | 18.92 s |
| A launch through receiving hi, including that wait | 19.04 s |
| Request and reply on the paired channel | 118.8 ms |
| All ten deliveries | 594.3 ms |
| Mean per delivery, ten messages | 59.4 ms |

Five consecutive round trips took 119.7, 118.8, 118.3, 118.7 and 118.7 ms. Those are measured on A's monotonic clock. The per-delivery figure is the average, not an independently measured one-way delay. Each worker started when scheduled, so don't interpret the 19 s as connection cost. The 100 ms target held for average single-message delivery on this route. Cold setup and the complete count took longer. One route cannot predict other networks.

## Model trials

[Qwen2.5 1.5B via Ollama 0.40.26](https://github.com/henry-md/codex-skills/actions/runs/52203104288) ran on one Linux x86-64 runner in eastus2. The model was local to both clients in both trials. In the public-relay run all bridge traffic left the machine and came back over the internet. This separates call overhead from inference on a common clock. The independent-computer test above used replay.

| Route | Trial count | Scenario | Wall (ms) | Model calls (ms) | Overhead (ms) |
|---|---:|---|---:|---:|---:|
| Local | 5 | Cold hi | 452.61 | 446.90 | **5.24** |
| Local | 5 | Warm count | 1718.67 | 1715.74 | **2.71** |
| Public relay | 1 | Cold hi | 828.20 | 480.85 | **347.36** |
| Public relay | 1 | Warm count | 1859.63 | 1721.49 | **138.13** |

Each column reports its own median. Overhead is computed per run before taking the median. Pairing took 4.47 ms locally and 318.82 ms via the relay. The relay added about 13.8 ms per number from this location. The 0.5B model sometimes answered hi itself, and an earlier counting instruction elicited 2 on the first turn. Failed trials were rejected. The final counting prompts ask for the literal digit 1, then ask for the peer's last integer plus one. No corrective retries are timed as successes.

Two separate interactive **gpt-5.6-luna** agents at low effort also completed the transcript on the Mac, using the original counting prompts. One earlier attempt failed exact matching when A said hi instead of asking B to say it. The successful trial began when the second process launched, 27.79 s after the first.

| Interactive test | Setup | Sum of deliveries | Wall including chat turns |
|---|---:|---:|---:|
| Hi | 5.74 ms | 2.95 ms | 10.50 s |
| Count | Already paired | 4.27 ms | 154.67 s |

The interactive numbers include separate agent scheduling and tool waits in wall time. Delivery timestamps bracket the handoff from one adapter's stdin to receipt by the other adapter. Do not use them to estimate raw inference time. The timed transcript is in [measurements.json](measurements.json).

## Optimization history

On Apple silicon using macOS, Python 3.14.2, Node 25.8.0 and Go 1.26.0. Times are in ms. Each cell gives the median and 95th percentile across trials. Each trial started two fresh processes. The intermediate prototypes are retained as measurements only.

| Transport | Trials | Hi p50 / p95 | Count p50 / p95 |
|---|---:|---:|---:|
| Original CLI with instant GitHub fixture | 8 | 708.52 / 722.94 | 2627.14 / 3300.62 |
| Persistent Python pipes | 60 | 18.74 / 19.97 | 0.477 / 0.603 |
| Go binary directly | 60 | 4.66 / 5.62 | 0.320 / 0.411 |
| Stripped Go binary with buffered driver | 100 | 4.55 / 5.38 | 0.252 / 0.322 |
| Shipped local launcher and buffered driver | 100 | 6.67 / 8.04 | 0.204 / 0.295 |
| Remote clients with local HTTP/2 fixture | 50 | 94.71 / 100.82 | 3.547 / 4.313 |

The shipped launcher checks the build cache and sets up a private directory. A fresh Go build took 2.27 s here. The slowest launch in the 100-run local sample took 139 ms through hi. The median single delivery in the warm count was 0.020 ms. The old CLI fixture runs the original Node commands, including their 250 ms polling sleep, with no GitHub network latency. The HTTP/2 fixture replaces DNS, TLS and the internet with paired streams and pipes. Neither fixture measures WAN performance.

## Repeat from the skill directory

On macOS or Linux, use Python 3.9+, Go 1.24+ for the local build and Node 24+ for the other paths. Start an Ollama server and pull the indicated model first for the model trial. A different OpenAI-compatible endpoint can be supplied with `--url` and `--model`. For HTTPS only, a key may be supplied via BRIDGE_BENCH_API_KEY.

```sh
bash scripts/local --build
python3 benchmarks/bench.py --model qwen2.5:1.5b --runs 5 --out /tmp/bridge-model.json
python3 benchmarks/bench.py --model replay --runs 100 --out /tmp/bridge-local.json
python3 benchmarks/bench.py --model replay --transport mailbox-offline --runs 8
python3 benchmarks/bench.py --model replay --transport remote-offline --runs 10
python3 benchmarks/test_local.py
node --test benchmarks/remote.test.mjs
```

To test the real public relay from a single machine use `--transport remote --runs 1` with either a model or replay. On **two separate machines**, use a fresh shared number and run `node benchmarks/peer.mjs A NUMBER` on one and `node benchmarks/peer.mjs B NUMBER` on the other. This sends synthetic benchmark traffic. Rate limits apply. Use your own ntfy origin for repeated remote runs. See [ntfy publishing limits](https://docs.ntfy.sh/publish/#limitations) and [subscriptions](https://docs.ntfy.sh/subscribe/api/).

For two interactive agents on the same Mac, choose one new absolute trace directory. Run `python3 benchmarks/live.py A DIRECTORY --model MODEL` and the equivalent command for B in two PTYs. Use the actual model ID. Each agent responds to each YOUR TURN prompt with one literal line. A's first line includes the word Say and the single quotes. Wait for DONE and run `python3 benchmarks/live.py report DIRECTORY`. The directory contains the synthetic conversation in cleartext. Do not reuse it for other messages.
