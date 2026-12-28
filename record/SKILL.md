---
name: record
description: Record a local Mac screen and both sides of a Zoom, Teams or browser meeting. Use for /record, start recording my call, check recording, stop recording or recover a Mac call video. Follows microphone changes including AirPods. Excludes telephone bridge calls, voice memos and requests about database records.
---

# Record a meeting on Mac

Run the bundled `scripts/record.py` on the Mac using `/usr/bin/python3 -B` and the absolute script path. It requires macOS 15+, Swift command-line tools, FFmpeg and ffprobe. No cloud service is involved.

Use the user's request to start, check, stop or recover. A bare `/record` means start now. Questions, installation and checks do not authorize capture. Record only authorized calls and respect meeting restrictions. Briefly mention that the entire main display, system audio and local microphones are captured, including unrelated windows and speech while the meeting app is muted. Do not change call routing, invite people, or switch to the meeting app's recorder without direction.

## Actions

- `status` reads the latest session without starting anything. Check before starting another recorder.
- `check` builds the helper if necessary and reports access without opening the mic or screen. If a sandbox blocks device access or writing to Movies, say so promptly. Use the installed Start Recording shortcut on the Mac if available to the user. Don't claim a recording began.
- `start` runs in the foreground. Launch in a persistent command session with a short initial yield. Select `--app zoom`, `--app teams` or `--app browser` when known. Otherwise the default auto mode prefers active native call apps. Set `--minutes N` for a requested limit. The default safety stop is 180 minutes. Keep the process alive. A call ending does not stop this recorder. If a permission prompt appears, tell the user which app needs Microphone or Screen & System Audio Recording access.
- `status` again after startup. Wait for state `recording`, check that a screen track and mic are ready, and inspect `missing`, `input`, `route` and `signalSeen`. Report any degradation. Silence before another person speaks is inconclusive. A positive level is evidence of sound, not identification of a speaker. If starting fails, inspect the reported error and avoid duplicate attempts.
- `stop` requests a graceful shutdown from any chat. Poll `status` through `finalizing` to `finished`. Verify the file, report its path, duration and any warnings. A second stop is safe. Leave Zoom or Teams running.
- `recover` retries assembly after interruption. It uses the latest session or `--run SESSION_DIRECTORY_NAME`. Never overwrite a finished movie. If a custom `--root` was used, supply the same absolute path to every command.

## How to interpret results

ScreenCaptureKit records primary and backup movies with system sound. Core Audio identifies the active app input by device ID. A separate built-in microphone capture continues during switches. Other microphones start only when selected. In a browser, multiple calls or tabs can make the input ambiguous. The supervisor restarts failing processes. The mixer uses the built-in mic when external samples are unavailable and reports source durations in `voiceSeconds`. A backup can only hear speech within its range.

The default is `~/Movies/Call Recordings/<session>/Call.mp4`. Original tracks and logs remain private there for recovery. Use a folder outside any Git checkout. Keep recordings, diagnostics and device metadata out of Git and never upload them merely to install or update the skill.
