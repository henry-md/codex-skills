"""Process-level exercise of the real supervisor with a synthetic capture helper."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"scripts"))
import record
import monitor
import finalize

# No real mic, screen, call app or macOS privacy prompt.
FAKE = r'''
import json, os, sys, time
from pathlib import Path
from monitor import setup_clock, clock
setup_clock()
role, dst = sys.argv[1:3]
start = clock()
print(json.dumps(dict(event="started",clock=start)), flush=True)
if role=="mic":
    with open(dst, "wb", buffering=0) as f:
        while True:
            f.write(b"\x40\x02" * 480)
            time.sleep(.02)
else:
    # A dummy growing file and progress records, no access to the display.
    with open(dst, "wb", buffering=0) as f:
        while True:
            f.write(b"0")
            print(json.dumps(dict(event="recording",peak={"system_audio":.25},
                  samples=dict(video=f.tell(),system_audio=f.tell()))), flush=True)
            time.sleep(.05)
'''


@unittest.skipUnless(sys.platform=="darwin","requires Mac host clock")
class ProcessTests(unittest.TestCase):
    def test_stalls_restarts_and_stop(self):
        monitor.setup_clock()
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            helper = folder / "fake"
            helper.write_text("#!"+sys.executable+" -B\n"+FAKE)
            helper.chmod(0o700)
            mon = monitor.Monitor(helper,folder,"zoom")
            devices = [dict(uid=x,name="Built-in" if x=="b" else "Pods",builtin=x=="b") for x in "bpq"]
            def cycle(uid):
                return mon.cycle(dict(default="b",devices=devices,
                                     apps=[dict(bundle="us.zoom.xos",inputs=[uid])]))
            with patch.dict(os.environ, {"PYTHONPATH":str(record.SOURCE)}):
                try:
                    for uid in ("b","p","q","b","q"):
                        deadline = time.time()+4
                        while time.time()<deadline:
                            status = cycle(uid)
                            if not status["missing"]:
                                break
                            time.sleep(.05)
                        self.assertEqual(status["missing"],[])
                        self.assertEqual(status["state"],"recording")
                        if uid!="b":
                            self.assertEqual(mon.tracks["selected"].uid,uid)
                            self.assertTrue(status["tracks"]["selected"]["signalSeen"])
                    main = mon.tracks["screen"]
                    built = mon.tracks["builtin"]
                    old = mon.tracks["selected"]
                    old.proc.kill()
                    old.proc.wait(timeout=2)
                    self.assertIn("selected",cycle("q")["missing"])
                    deadline = time.time()+4
                    while cycle("q")["missing"] and time.time()<deadline:
                        time.sleep(.05)
                    self.assertIsNot(mon.tracks["selected"],old)
                    self.assertIs(mon.tracks["screen"],main)
                    self.assertIs(mon.tracks["builtin"],built)
                finally:
                    for t in mon.tracks.values():
                        t.retire("end")
                    while mon.closing:
                        mon.reap()
                        time.sleep(.02)
                entries = list(finalize.events(folder/"parts.jsonl"))
                self.assertEqual(sum(e["event"]=="launch" for e in entries),7)
                self.assertEqual(sum(e["event"]=="end" for e in entries),7)


if __name__=="__main__":
    unittest.main(verbosity=2)
