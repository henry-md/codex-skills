"""Local device selection and capture supervision. Never sets system audio routes."""
import array
import ctypes
import json
import os
import re
import shutil
import signal
import subprocess
import time
from pathlib import Path

APPS = {
    "zoom": re.compile(r"^us\.zoom\.|^com\.zoom\.", re.I),
    "teams": re.compile(r"^com\.microsoft\.teams", re.I),
    "browser": re.compile(r"^(com\.(google\.Chrome|apple\.(Safari|WebKit)|brave\.Browser|microsoft\.edgemac|thebrowser\.|openai\.atlas)|org\.mozilla\.firefox|company\.thebrowser\.)", re.I),
}


def choose(snapshot, target="auto", previous=None):
    """App-specific selections take precedence over the macOS default, even in a browser."""
    devices = {d["uid"]: d for d in snapshot["devices"]}
    builtin = next((u for u, d in devices.items() if d["builtin"]), None)
    default = snapshot.get("default")
    groups = [("zoom", "teams"), ("browser",)] if target == "auto" else [(target,)]
    for group in groups:
        apps = [p for p in snapshot["apps"] if any(APPS[g].search(p["bundle"]) for g in group)]
        if not apps:
            continue
        ids = {u for p in apps for u in p["inputs"] if u in devices}
        if len(ids) == 1:
            return builtin, ids.pop(), "app"
        if not ids and default in devices:
            return builtin, default, "system default (app input not reported)"
        if previous in ids:
            return builtin, previous, "ambiguous, keeping previous"
        return builtin, builtin, "ambiguous, using built-in"
    return builtin, builtin, "no active call input"


def clock():
    # The absolute clock also used by CMClockGetHostTimeClock, independent of Python version.
    return _ticks() * _scale


def setup_clock():
    global _ticks, _scale
    lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
    _ticks = lib.mach_absolute_time
    _ticks.restype = ctypes.c_uint64
    pair = (ctypes.c_uint32 * 2)()
    if lib.mach_timebase_info(ctypes.byref(pair)) or not pair[1]:
        raise RuntimeError("No host clock")
    _scale = pair[0] / pair[1] / 1e9


def atomic(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj) + "\n")
    tmp.replace(path)


def read_devices(binary):
    return json.loads(subprocess.check_output([binary, "devices"], timeout=2))


class Track:
    def __init__(self, owner, role, uid, name):
        self.owner, self.role, self.uid, self.name = owner, role, uid, name
        self.is_mic = uid is not None
        self.key = "%s-%04d" % (role, owner.number)
        self.path = owner.run / (self.key + (".pcm" if self.is_mic else ".mov"))
        self.log = owner.run / (self.key + ".log")
        args = [owner.binary, "mic" if self.is_mic else role, self.path]
        if self.is_mic:
            args.append(uid)
        self.begin = self.changed = clock()
        self.size = self.peak = self.frames = self.audio = self.held = 0
        self.last_video = self.last_audio = self.begin
        self.pos = 0
        self.started = self.heard = False
        with self.log.open("xb") as log:
            self.proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=log,
                                         stderr=subprocess.STDOUT, start_new_session=True)
        self.event("launch")

    def event(self, action, reason=""):
        event = dict(key=self.key, event=action, role=self.role, name=self.name,
                     clock=clock(), reason=reason)
        with (self.owner.run / "parts.jsonl").open("a") as f:
            print(json.dumps(event), file=f)

    def retire(self, reason):
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
        self.owner.closing.append((self.proc, clock()))
        self.event("end", reason)

    def update(self, now):
        with self.log.open("rb") as log:
            log.seek(self.pos)
            for line in log:
                if not line.endswith(b"\n"):
                    break
                self.pos += len(line)
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row.get("event") == "started":
                    self.started = True
                if row.get("event") == "recording":
                    self.peak = row["peak"].get("system_audio", 0)
                    counts = row["samples"]
                    frames = counts.get("video", 0) + counts.get("held", 0)
                    self.held = counts.get("held", 0)
                    if frames > self.frames:
                        self.frames, self.last_video = frames, now
                    if counts.get("system_audio", 0) > self.audio:
                        self.audio, self.last_audio = counts["system_audio"], now
        if self.proc.poll() is not None:
            return "process exited"
        size = self.path.stat().st_size if self.path.exists() else 0
        if size > self.size:
            self.size, self.changed = size, now
            if self.is_mic:
                with self.path.open("rb") as f:
                    f.seek(max(0, size-48000))
                    raw = f.read()
                samples = array.array("h", raw[:len(raw)//2*2])
                self.peak = max(map(abs, samples[::4]), default=0) / 32768
        if self.peak > .0003:
            self.heard = True
        if not self.started and now-self.begin > 12:
            return "no initial samples"
        if now-self.changed > (5 if self.is_mic and self.started else 16):
            return "file stalled"
        if not self.is_mic and now-min(self.last_video, self.last_audio) > 14:
            return "video or audio stalled"

    def status(self, now):
        ready = self.started and self.size > 0
        ready &= (now-self.changed < 3 if self.is_mic else
                  self.frames > 0 and self.audio > 0 and now-min(self.last_video, self.last_audio) < 6)
        return dict(source=self.name, part=self.key, bytes=self.size,
                    ready=ready, peak=round(self.peak, 5), signalSeen=self.heard, heldFrames=self.held)


class Monitor:
    def __init__(self, binary, run, target):
        self.binary, self.run, self.target = binary, run, target
        self.tracks, self.closing, self.retry, self.failures = {}, [], {}, {}
        self.number = 0
        self.choice = self.builtin = None
        self.route = "starting"
        self.names = {}
        self.stop = False

    def reap(self):
        self.closing = [(p, t) for p, t in self.closing if p.poll() is None]
        for p, t in self.closing:
            if clock()-t > 10:
                p.kill()

    def interrupt(self, *_):
        self.stop = True

    def cycle(self, snapshot):
        now = clock()
        if snapshot and snapshot.get("devices"):
            self.builtin, self.choice, self.route = choose(snapshot, self.target, self.choice)
            self.names = {d["uid"]:d["name"] for d in snapshot["devices"]}
        else:
            self.route = "device lookup failed, keeping previous inputs"
        wanted = {"screen": None, "backup": None}
        if self.builtin:
            wanted["builtin"] = self.builtin
        if self.choice and self.choice != self.builtin:
            wanted["selected"] = self.choice
        for role, tr in list(self.tracks.items()):
            swapped = role not in wanted or tr.uid != wanted[role]
            issue = "input changed" if swapped else tr.update(now)
            if issue:
                self.tracks.pop(role)
                tr.retire(issue)
                if not swapped:
                    key = (role, tr.uid)
                    n = self.failures[key] = (0 if now-tr.begin > 30 else self.failures.get(key, 0))+1
                    self.retry[key] = now + min(10, .25*2**min(n, 6))
        for role, uid in wanted.items():
            if role not in self.tracks and now >= self.retry.get((role, uid), 0):
                self.number += 1
                self.tracks[role] = Track(self, role, uid, self.names.get(uid, role))
        self.reap()
        status = {role:tr.status(now) for role, tr in self.tracks.items()}
        ready = lambda role: status.get(role, {}).get("ready", False)
        state = "recording" if (ready("screen") or ready("backup")) and (ready("builtin") or ready("selected")) else "starting"
        return dict(state=state, route=self.route, input=self.names.get(self.choice),
                    tracks=status, missing=[r for r in wanted if not ready(r)],
                    updated=time.time(), directory=str(self.run))

    def supervise(self, minutes):
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, self.interrupt)
        began = clock()
        healthy = began
        reported = False
        try:
            while not self.stop and not (self.run / "STOP").exists():
                try:
                    snapshot = read_devices(self.binary)
                except (subprocess.SubprocessError, ValueError):
                    snapshot = None
                status = self.cycle(snapshot)
                atomic(self.run / "status.json", status)
                if status["state"] == "recording":
                    healthy = clock()
                    if not reported:
                        print(json.dumps(status), flush=True)
                        reported = True
                if clock()-healthy > 32:
                    return "Capture unhealthy for 32 seconds. Check macOS permissions and devices."
                if clock()-began >= minutes*60:
                    return "duration limit"
                if shutil.disk_usage(self.run).free < 1024**3:
                    return "low disk space"
                time.sleep(.35)
            return "stopped"
        finally:
            for track in self.tracks.values():
                track.retire("stopped")
            while self.closing:
                self.reap()
                time.sleep(.05)
