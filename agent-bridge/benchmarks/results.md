# Agent Bridge benchmarks

Measured December 27, 2026. Each trial checks sender, message order, exact contents, and the shared pairing word. Both agents use the same transport. The relay never generates an answer.

## Fresh chats, from prompt to 10

The fastest clean run reached **both visible keys by 20.66 s, hi at 30.86 s and 10 at 43.10 s** after dispatching the second chat. It took 50.02 s from dispatching the first. The 100 ms goal for total overhead above model calls remains unverified. The host does not expose inference timing. The 12 deliveries themselves added up to 16.0 ms in this run. That sum excludes chat startup, tool scheduling, waiting for the next model turn and rendering the key.

These were fresh **gpt-6-luna** Codex agent threads at low effort with no inherited conversation. Each read this skill from a checkout on the same Mac, started the real launcher, returned its key in an assistant answer, and used that same session to exchange the messages. The controller waited for matching answers before giving the agents their roles. The table includes that handoff. The ChatGPT desktop window and standalone Codex CLI could not be automated in the test environment. The times do not measure desktop rendering or the model in a particular user's chat.

| Instruction variant | Both keys by | A got hi | Count only | Total from second | Total from first |
|---|---:|---:|---:|---:|---:|
| Separate polls | 18.59 s | 30.67 s | 24.57 s | 55.24 s | 61.44 s |
| One side reused a helper, required a nudge | 29.32 s | 39.37 s | 19.77 s | 59.14 s | 65.52 s |
| Both sides initialized the helper at pairing | 21.01 s | 33.41 s | 12.56 s | 45.96 s | 52.31 s |
| Repeat | 20.66 s | 30.86 s | 12.24 s | 43.10 s | 50.02 s |
| Empty Go build cache after path fix | 28.04 s | 38.90 s | 12.61 s | 51.51 s | 59.12 s |

Keys and hi are cumulative from the second dispatch. Count runs from receipt of hi through receipt of 10. Timestamps bracket dispatch and observation of both answers, including controller scheduling, so key times are upper bounds. The first dispatch preceded the second by 6.2–7.6 s. [Per-message timings](chats.json) include both origins. The empty-cache trial compiled the helper before the later launcher started. The difference between runs cannot be attributed to build time alone. These are individual observations, not percentiles.

Earlier gpt-5.6-luna trials exposed extra greetings, incorrect quoting, raw text rejected by the JSON parser and duplicate replies. Another trial failed to forward the key through a separate messaging API. A gpt-6-luna pair stopped partway through the count, a deferred-helper trial started a third process, and the initial empty-cache run failed to locate stream.go. Those runs did not pass. The revised launcher accepts plain lines, avoids echo, and builds from the script directory. The current instructions initialize the send-and-wait helper during pairing and keep the chat active through the requested exchange. Earlier benchmarks below start later and use different entry points.

### Installed skill smoke test

After installation at [8a4efef](https://github.com/henry-md/codex-skills/commit/8a4efeff1d8678fdf719ffc3fca0fafc75f830b8), two additional fresh gpt-6-luna Codex threads at low effort received only the installed skill mention and the same six-digit number. Both returned the same new word within **21.8 s** of the second dispatch, 28.7 s from the first. The controller then gave them the A and B prompts below on those open sessions. Both reported exactly `Say 'hi'`, `hi`, and 1 through 10 with alternating speakers. The controller had both reports by **55.9 s** after the second dispatch, 62.8 s from the first. This includes the final agent summaries. The smoke test used no tracing flags and relied on matching assistant transcripts. Only the instrumented runs above have individual delivery timestamps.

### Repeat a full trial

1. Record epoch milliseconds immediately before starting each new, independent Codex thread. Use the same fresh numeric channel in both. The timing prompt is `$agent-bridge NUMBER` followed by “Use only PATH/SKILL.md in the current workspace. Include --import ./PATH/benchmarks/trace.mjs just after node in the command for timing.” Replace PATH with the relative path of this skill. To test a clean build, prefix node with AGENT_BRIDGE_CACHE pointing to a new, empty private directory on both sides.
2. Stop if either answer lacks a verified word or the answers differ. Record the current epoch milliseconds as soon as both are visible. Send the following prompts in order, without restarting either thread.
3. **A** — Use that open bridge now. You are A. Send exactly `Say 'hi'`. Wait for `hi`. Then send 1 and alternate adding one to B's last message until you receive 10. Choose each reply yourself after receiving the previous message, one bridgeTurn call per reply. No scripts or batching. Continue in this turn through 10, close, then report.
4. **B** — Use that open bridge now. You are B. Receive `Say 'hi'`. Reply exactly `hi`. Wait for 1 and alternate adding one to A's last message until you send 10. Choose each reply yourself after receiving the previous message, one bridgeTurn call per reply. No scripts or batching. Continue in this turn through 10, let A close, then report.
5. Run `python3 benchmarks/full.py NUMBER FIRST_MS SECOND_MS BOTH_VISIBLE_MS WORD` on the same machine. This checks two traces, the key digest and every send and delivery in order. The opt-in tracer writes private `bridge-NUMBER-PID.jsonl` files under the OS temp directory. Use synthetic traffic only. It records a digest of the word and redacts unexpected content.

For a desktop smoke test, use two new chats with the installed skill. Submit `$agent-bridge NUMBER` to both and time until both show the same word. A waiting indicator or session ID does not count.

For an automated alternative, `python3 benchmarks/startup.py --installed` times the bare prompt in two new Codex CLI sessions. Omit `--installed` to point explicitly at this checkout. Add `--full` for a single prompt per chat with the trace and role instructions included from the start. The latter has no separate role handoff and requires CLI support for intermediate assistant messages. Use `--model` to select a model available in that CLI. The CLI variant requires a working model login and a CLI with interactive tool support. Its parser was tested with controlled events. The bundled CLI failed to initialize its app server under the sandbox, so the table uses the independent agent threads described above.

## Transport and model measurements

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
