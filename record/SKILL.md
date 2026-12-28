---
name: record
description: >-
  Always use this skill first for ANY request to record a Zoom or Microsoft Teams call or meeting on Mac, including desktop and browser calls. Trigger even without /record, when recording is part of joining or hosting, or when a follow-up changes the link, host, meeting or microphone. Includes “record this call”, “make sure it’s recording everyone”, “join and record”, local screen or audio capture, verifying, stopping, saving, troubleshooting and recovering meeting recordings. Also handles Google Meet. Excludes phone bridges, voice memos and database records.
---

# Record a meeting on Mac

## Local recording only

Use the bundled ScreenCaptureKit recorder. **Never use Zoom or Teams Record, request host permission, send a meeting message, add a recording bot or start cloud recording.** This applies even if the call is urgent, the user is the host or local capture fails. Do not offer a host approval request as a fallback. Keep the meeting's audio routing unchanged.

Use the user's request to determine the action. A bare `/record` means start now. Installation, questions, status checks and requests to find an existing recording do not authorize new capture. Record only authorized meetings and respect meeting restrictions. Explain briefly that local capture includes the entire main display, system audio and local speech even while muted in the meeting. macOS may ask for local screen and microphone access. Do not promise invisibility or bypass restrictions.

## Start and verify

Run `/usr/bin/python3 -B` followed by the absolute path to this skill's `scripts/record.py` and the action below. Requires macOS 15+, Swift command-line tools, FFmpeg and ffprobe. Keep the same `--root` across commands if supplied.

1. Run `status` before starting. Match the intended meeting and current session. If a recorder is active, verify it before considering another. If asked to stop an old session and record a new one, treat those as two distinct actions.
2. Run `check` in the environment that will run the recorder. This builds the helper without starting capture. Check for a writable destination, sufficient disk space, a visible built-in microphone and local permissions. If only a macOS grant is missing, `start` can prompt locally. If blocked, immediately report **Recording has not started** and the specific cause. If installed, point the user to `~/Movies/Call Recordings/Start Recording.command` to run on their Mac. Recheck status before reporting success. Never silently change recording methods.
3. Run `start --app zoom`, `start --app teams` or `start --app browser` in a persistent foreground session with a short initial yield. Use `start` alone for automatic app selection. Keep the process alive. The default safety stop is 180 minutes. Set `--minutes N` for a requested limit. Leaving a call does not stop the recorder.
4. Run `status` until the **current** session says `recording`. Verify increasing bytes on a ready screen track with system audio and a ready microphone. Inspect `missing`, `input`, `route`, `peak` and `signalSeen`. Report degraded tracks or unconfirmed audio. A positive level cannot identify a speaker. Recheck after a link, meeting, app or device change. A solo test, a running process or live transcription cannot verify the target call.
5. If startup fails, promptly report the error and avoid duplicate attempts. If an active capture becomes unhealthy, check the supervisor and report any gap. Do not claim both sides were captured without evidence.

## Stop and recover

- `stop` requests graceful shutdown from any chat. Poll `status` through `finalizing` to `finished`. Confirm the output path, duration and warnings for the intended session. Leave the meeting running.
- `recover` retries assembly after interruption, using the latest session or `--run SESSION_DIRECTORY_NAME`. Never overwrite a finished movie.
- The default movie is `~/Movies/Call Recordings/<session>/Call.mp4`. Original tracks and logs remain there for recovery. Keep recordings, diagnostics and device metadata out of Git. Never upload them to install or update this skill.

## Microphone changes

ScreenCaptureKit records primary and backup movies with system sound. Core Audio identifies the active app input by device ID. A separate built-in microphone continues during switches. Other microphones start when selected. In a browser, multiple tabs or calls can make the route ambiguous. The supervisor restarts failed processes. The mixer uses the built-in mic when external samples are unavailable and reports source durations in `voiceSeconds`. The backup only hears speech within its range.

## Learnings

**2026-12-28 — Zoom recording missed after a meeting switch.** The local helper had no access to screen capture or audio devices in the execution environment. The agent switched to Zoom's recorder and verified a solo test. After joining a different host's meeting, Zoom required host approval. The agent stopped at the prompt. Transcription was on, but the actual call had no local recording. Preflight the local recorder, report blockers immediately and verify the intended meeting again after every switch. Never substitute the meeting app's recorder.

For each new failure, append a short dated entry here with the symptom, verified cause or remaining uncertainty, impact, and prevention or verification step. Keep the lesson generic. Omit names, meeting IDs, links, call content, device identifiers, files and raw logs from this public skill.
