"""Recover segments by host time. Keep the original tracks for independent recovery."""
import array
import json
import math
import os
import subprocess
import tempfile
from collections import Counter
from contextlib import ExitStack
from pathlib import Path

RATE = 24000
BLOCK = RATE // 50


def probe(path):
    return json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-show_streams", "-show_format",
        "-of", "json", str(path)]))


def events(path):
    if path.exists():
        with path.open(errors="replace") as f:
            for line in f:
                try:
                    row = json.loads(line)
                    if isinstance(row, dict):
                        yield row
                except ValueError:
                    continue


def inventory(run):
    parts, warnings = {}, []
    for event in events(run / "parts.jsonl"):
        key = event["key"]
        if not isinstance(key, str) or not key.replace("-", "").isalnum():
            raise ValueError("Invalid segment name")
        if event["event"] == "launch":
            parts[key] = event
        elif key in parts:
            parts[key]["end"] = event["clock"]
    valid = []
    for key, part in parts.items():
        role = part["role"]
        media = run / (key + (".pcm" if role in ("builtin", "selected") else ".mov"))
        row = next((e for e in events(run / (key + ".log")) if e.get("event") == "started"), None)
        if not row or not media.exists() or not media.stat().st_size:
            warnings.append(key + " produced no usable samples")
            continue
        t = row["clock"]
        try:
            if media.suffix == ".mov":
                meta = probe(media)
                video = next(s for s in meta["streams"] if s["codec_type"] == "video")
                streams = {s["codec_type"]:s for s in meta["streams"]}
                def extent(kind):
                    stream = streams.get(kind)
                    if not stream:
                        return (t, t)
                    begin = t + max(0, float(stream.get("start_time", 0)))
                    return begin, min(begin + float(stream["duration"]), part.get("end", math.inf))
                v0, v1 = extent("video")
                a0, a1 = extent("audio")
                if v1 <= v0:
                    raise ValueError("No video samples")
                part.update(size=(video["width"], video["height"]), origin=t)
                if not (a1 > a0 and a0 <= v0 + .08 and a1 >= v1 - .08):
                    warnings.append(key + " has incomplete system audio")
                # Cut at stream boundaries so a healthy backup can take over if
                # either primary track ends early. Tolerate normal encoder delay.
                if a1 > a0:
                    if abs(a0-v0) <= .08:
                        a0 = v0
                    if abs(a1-v1) <= .08:
                        a1 = v1
                cuts = sorted({v0, v1, min(v1,max(v0,a0)), min(v1,max(v0,a1))})
                for a,b in zip(cuts,cuts[1:]):
                    valid.append(dict(part, path=media, start=a, end=b, audio=a0<=a and b<=a1))
                continue
            else:
                duration = media.stat().st_size // 2 / RATE
        except (ValueError, KeyError, StopIteration, subprocess.CalledProcessError):
            warnings.append(key + " failed validation")
            continue
        end = min(t + duration, part.get("end", math.inf))
        if end > t:
            valid.append(dict(part, path=media, start=t, end=end))
    return valid, warnings


def video_plan(parts):
    videos = [p for p in parts if p["role"] in ("screen", "backup")]
    if not videos:
        raise RuntimeError("No usable screen recording. Original files have been retained.")
    videos.sort(key=lambda p: (not p["audio"], p["role"] != "screen", -p["start"]))
    points = sorted({p[k] for p in videos for k in ("start", "end")})
    result = []
    for a, b in zip(points, points[1:]):
        source = next((v for v in videos if v["start"] <= a and b <= v["end"]), None)
        if result and result[-1][2] is source:
            result[-1][1] = b
        else:
            result.append([a, b, source])
    # Prefer the main timeline when the duplicate only extends it by a few frames.
    if len(result) > 1:
        for i in (-1, 0):
            a, b, p = result[i]
            if len(result) > 1 and p and p["role"] == "backup" and b-a < .25:
                result.pop(i)
    return result


def render_voice(parts, start, duration, dest):
    """Never sum two microphones. Fill gaps and digital silence from the built-in mic."""
    microphones = [p for p in parts if p["role"] in ("selected", "builtin")]
    microphones.sort(key=lambda p: (p["role"] != "selected", -p["start"]))
    counts = Counter()
    total = round(duration * RATE)
    with dest.open("xb") as out, ExitStack() as files:
        handles = {}
        previous = None
        tail = 0
        for pos in range(0, total, BLOCK):
            n = min(BLOCK, total - pos)
            data, key = bytes(2*n), "missing"
            for mic in microphones:
                offset = pos - round((mic["start"] - start)*RATE)
                if offset < 0 or offset+n > round((mic["end"] - mic["start"])*RATE):
                    continue
                path = mic["path"]
                if path not in handles:
                    handles[path] = files.enter_context(path.open("rb"))
                fp = handles[path]
                fp.seek(2*offset)
                sample = fp.read(2*n)
                if len(sample) != n*2:
                    continue
                if sample == bytes(2*n):
                    if key == "missing":
                        data, key = sample, "silent"
                    continue
                data, key = sample, mic["key"]
                break
            if key != previous:
                # A short ramp suppresses a click without overlapping callers.
                ramp = array.array("h", data)
                k = min(n, RATE//200)
                for i in range(k):
                    ramp[i] = round((tail*(k-i-1) + ramp[i]*(i+1))/k)
                data, previous = ramp.tobytes(), key
            tail = int.from_bytes(data[-2:], "little", signed=True)
            counts[key] += n
            out.write(data)
    return {key:round(n/RATE, 3) for key, n in counts.items()}


def ffmpeg(*args):
    subprocess.run(["ffmpeg", "-nostdin", "-n", "-hide_banner", "-loglevel", "error",
                    "-xerror", *map(str, args)], check=True)


def recovery(plan, work):
    """Normalize recovered spans before concatenation. Preserve time even for an outage."""
    width, height = max(p["size"] for _, _, p in plan if p)
    entries = []
    for i, (a, b, p) in enumerate(plan):
        path = work / ("span-%04d.mov" % i)
        length = "%.7f" % (b-a)
        source = (["-ss", "%.7f" % (a-p["origin"]), "-i", p["path"]] if p else
                  ["-f", "lavfi", "-i", f"color=black:s={width}x{height}:r=30"])
        if not p or not p["audio"]:
            source += ["-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo"]
        ffmpeg(*source, "-map", "0:v:0", "-map", "0:a:0" if p and p["audio"] else "1:a:0",
               "-vf", f"scale={width}:{height},setsar=1,fps=30,tpad=stop_mode=clone:stop_duration={length}",
               "-af", "aresample=48000:async=1:first_pts=0,apad", "-t", length,
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
               "-ac", "2", "-c:a", "pcm_s16le", path)
        entries.append("file '%s'\nduration %s\n" % (path.name, length))
    listing = work / "spans.txt"
    listing.write_text("".join(entries))
    return ["-f", "concat", "-safe", "1", "-i", listing]


def finalize(run):
    run = Path(run)
    parts, warnings = inventory(run)
    plan = video_plan(parts)
    start = plan[0][0]
    duration = plan[-1][1] - start
    for a, b, p in plan:
        t = "%.2f–%.2fs" % (a-start, b-start)
        if p is None:
            warnings.append("Missing video and system audio at " + t)
        elif not p["audio"]:
            warnings.append("Missing system audio at " + t)
        elif p["role"] == "backup":
            warnings.append("Used backup at " + t)
    dest = run / "Call.mp4"
    if dest.exists():
        raise FileExistsError("Call.mp4 exists. Refusing to overwrite.")
    with tempfile.TemporaryDirectory(dir=run) as tmp:
        tmp = Path(tmp)
        voice, movie = tmp / "voice.pcm", tmp / "call.mp4"
        usage = render_voice(parts, start, duration, voice)
        if usage.get("missing", 0) > .05 or usage.get("silent", 0) > .05:
            warnings.append("Check mic coverage in the voiceSeconds report")
        first = plan[0][2]
        source = (["-i", first["path"]] if len(plan) == 1 and first and first["audio"] and abs(first["origin"]-start)<.02
                  else recovery(plan, tmp))
        # Video usually copies without a transcode. Preserve system audio even during mic gaps.
        mix = ("[0:a:0]aresample=48000:async=1:first_pts=0,apad[system];"
               "[1:a:0]aresample=48000,pan=stereo|c0=c0|c1=c0[voice];"
               "[system][voice]amix=inputs=2:normalize=0:duration=shortest,"
               "alimiter=limit=0.94:level=false:latency=true[mixed]")
        ffmpeg(*source, "-f", "s16le", "-ar", RATE, "-ac", 1, "-i", voice,
               "-filter_complex", mix, "-map", "0:v:0", "-map", "[mixed]",
               "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-t", duration,
               "-movflags", "+faststart", movie)
        meta = probe(movie)
        if ({s["codec_type"] for s in meta["streams"]} != {"audio","video"} or
                any(abs(float(s.get("duration", 0))-duration) > .3 for s in meta["streams"])):
            raise RuntimeError("Unexpected tracks or duration. Originals retained.")
        ffmpeg("-i", movie, "-map", "0:v", "-map", "0:a", "-f", "null", "-")
        os.link(movie, dest)
    return dict(file=str(dest), seconds=round(duration, 3), voiceSeconds=usage, warnings=warnings)
