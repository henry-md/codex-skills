#!/usr/bin/env python3
"""Run in a persistent interactive session. Status and stop can run in another one."""
import argparse
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from finalize import finalize
from monitor import Monitor, atomic, setup_clock

SOURCE = Path(__file__).resolve().parent
ROOT = Path.home() / "Movies" / "Call Recordings"
CACHE = Path.home() / "Library" / "Caches" / "local.codex.record"


def prepare(directory):
    directory = directory.expanduser().resolve()
    if any((p/".git").exists() or (p/".git").is_symlink() for p in (directory, *directory.parents)):
        raise RuntimeError("Refusing to store recordings or builds inside a Git checkout.")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if directory.owner() != Path.home().owner() or directory.stat().st_mode & 0o022:
        raise RuntimeError("Use a private directory owned by your account.")
    ignore = directory / ".gitignore"
    if not ignore.exists():
        with ignore.open("x") as f:
            f.write("*\n")
    return directory


def build():
    sources = sorted(SOURCE.glob("*.swift"))
    plist = SOURCE / "Info.plist"
    digest = hashlib.sha256(b"".join(p.read_bytes() for p in sources+[plist])).hexdigest()[:16]
    cache = prepare(CACHE)
    binary = cache / ("capture-" + digest)
    if not binary.exists():
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            out = Path(tmp) / "capture"
            subprocess.run(["/usr/bin/swiftc", "-O", "-parse-as-library", "-suppress-warnings",
                            "-module-cache-path", cache/"modules", *sources, "-o", out,
                            "-Xlinker", "-sectcreate", "-Xlinker", "__TEXT",
                            "-Xlinker", "__info_plist", "-Xlinker", plist], check=True)
            out.replace(binary)
    subprocess.run(["/usr/bin/codesign", "--verify", binary], check=True)
    return binary


@contextmanager
def lock(root):
    with (root/".lock").open("a+") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Another session is active. Use status or stop.")
        yield


def latest(root):
    marker = root / "latest.json"
    if not marker.exists():
        return None
    run = (root / json.loads(marker.read_text())["name"]).resolve()
    if run.parent != root or not run.is_dir():
        raise RuntimeError("Invalid session path")
    return run


def active(root):
    if not (root / ".lock").exists():
        return False
    with (root / ".lock").open("rb") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False


def show(root, stop=False):
    run = latest(root)
    if not run:
        return {"state":"idle"}
    status = json.loads((run/"status.json").read_text())
    if status["state"] in ("starting", "recording", "finalizing"):
        if not active(root):
            status["state"] = "interrupted"
        elif stop and status["state"] != "finalizing":
            (run/"STOP").touch()
            status["state"] = "stopping"
        elif status["state"] != "finalizing" and time.time()-status["updated"] > 6:
            status["state"] = "unresponsive"
    return status


def finish(run, reason):
    def update(state, **details):
        info = dict(state=state, directory=str(run), reason=reason, updated=time.time(), **details)
        atomic(run / "status.json", info)
        return info
    update("finalizing")
    try:
        result = finalize(run)
    except Exception as exc:
        update("failed", error=str(exc))
        raise
    return update("finished", **result)


def start(binary, root, args):
    with lock(root):
        if shutil.disk_usage(root).free < 2*1024**3:
            raise RuntimeError("Less than 2 GiB free. Free space before recording.")
        checks = json.loads(subprocess.check_output([binary,"check"]))
        if not checks["builtIn"]:
            raise RuntimeError("No built-in mic visible here. Check audio access on the Mac.")
        if not (checks["screen"] and checks["microphone"]):
            subprocess.run([binary,"authorize"], check=True)
        setup_clock()
        run = root / datetime.now().strftime("%Y-%m-%d_%H-%M-%S_%f")
        run.mkdir(mode=0o700)
        atomic(run/"status.json", dict(state="starting", updated=time.time(), directory=str(run)))
        atomic(root/"latest.json", {"name":run.name})
        print(f"Starting capture in {run}. Use stop or Control-C to finish.", flush=True)
        monitor = Monitor(binary, run, args.app)
        awake = subprocess.Popen(["/usr/bin/caffeinate", "-di", "-w", str(os.getpid())])
        try:
            reason = monitor.supervise(args.minutes)
            return finish(run, reason)
        finally:
            if awake.poll() is None:
                awake.terminate()
            awake.wait()


def main():
    os.umask(0o077)
    os.environ["PATH"] = "/usr/bin:/bin:/usr/sbin:/usr/local/bin:/opt/homebrew/bin"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["check", "start", "status", "stop", "recover"])
    parser.add_argument("--app", choices=["auto","zoom","teams","browser"], default="auto")
    parser.add_argument("--minutes", type=float, default=180)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--run", help="Session directory name under --root for recover")
    args = parser.parse_args()
    if not 0 < args.minutes <= 24*60:
        parser.error("Choose a duration between 0 and 1440 minutes")
    if args.action in ("status", "stop"):
        return show(args.root.expanduser().resolve(), stop=args.action=="stop")
    for cmd in ("ffmpeg", "ffprobe"):
        if not shutil.which(cmd):
            raise RuntimeError("Install FFmpeg including ffprobe before starting.")
    root = prepare(args.root)
    if args.action == "recover":
        with lock(root):
            run = (root/args.run).resolve() if args.run else latest(root)
            if not run or run.parent != root or not (run/"parts.jsonl").is_file():
                raise RuntimeError("No session found")
            if (run/"Call.mp4").exists():
                raise RuntimeError("Call.mp4 already exists. It has not been changed.")
            return finish(prepare(run), "recovered")
    binary = build()
    if args.action == "check":
        return dict(json.loads(subprocess.check_output([binary,"check"])), root=str(root),
                    ffmpeg=shutil.which("ffmpeg"), freeGiB=round(shutil.disk_usage(root).free/1024**3,1))
    return start(binary, root, args)


if __name__ == "__main__":
    try:
        print(json.dumps(main(), indent=2))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        sys.exit(f"record: {exc}")
