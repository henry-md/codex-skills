"""Synthetic tests only. Never access a screen, audio device or call."""
import array
import json
import math
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import finalize as media
import monitor
import record

DEVICES = [dict(uid=u, builtin=(u=="b"), name=("MacBook" if u=="b" else "AirPods")) for u in ("b","p","q")]


def snap(uid, bundle="us.zoom.xos"):
    return {"devices":DEVICES, "default":"b", "apps":[{"inputs":[uid], "bundle":bundle}]}


def tone(hz, duration):
    rate = media.RATE
    return array.array("h", (int(4800*math.sin(2*math.pi*hz*i/rate)) for i in range(round(duration*rate)))).tobytes()


class Recorder(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.run = Path(self.tmp.name)

    def part(self, key, start, length, hz=None, width=160):
        role = key.split("-")[0]
        with (self.run/"parts.jsonl").open("a") as f:
            for action, at in [("launch",start-.1), ("end",start+length)]:
                print(json.dumps(dict(event=action, role=role, key=key, clock=at)), file=f)
        (self.run/(key+".log")).write_text(json.dumps(dict(event="started",clock=start))+"\n")
        if role in ("selected","builtin"):
            (self.run/(key+".pcm")).write_bytes(tone(hz,length))
        else:
            media.ffmpeg("-f","lavfi","-i",f"testsrc2=s={width}x90:r=30",
                         "-f","lavfi","-i","sine=f=900:r=48000",
                         "-c:v","libx264","-pix_fmt","yuv420p","-ac","2",
                         "-c:a","aac","-t",length,self.run/(key+".mov"))

    def test_device_priority(self):
        for bundle in ("us.zoom.xos","com.microsoft.teams2","com.google.Chrome.helper"):
            self.assertEqual(monitor.choose(snap("p",bundle))[:2], ("b","p"))
        x = snap("p")
        x["apps"].append({"bundle":"com.google.Chrome.helper","inputs":["q"]})
        self.assertEqual(monitor.choose(x)[1],"p")
        self.assertEqual(monitor.choose(x,"browser")[1],"q")
        x["apps"] = []
        x["default"] = "p"
        self.assertEqual(monitor.choose(x)[1],"b")

    def test_switches_same_name_disconnection_and_restart(self):
        with patch.object(monitor, "clock", return_value=123.0), patch.object(monitor.subprocess,"Popen") as launch:
            launch.return_value.poll.return_value = None
            mon = monitor.Monitor("stub", self.run, "zoom")
            mon.cycle(snap("b"))
            keep = mon.tracks["builtin"]
            mon.cycle(snap("p"))
            self.assertEqual(launch.call_args[0][0][-1],"p")
            a = mon.tracks["selected"]
            mon.cycle(snap("q"))
            self.assertIsNot(a,mon.tracks["selected"])
            self.assertEqual(launch.call_args[0][0][-1],"q")
            mon.cycle(snap("b"))
            self.assertNotIn("selected",mon.tracks)
            self.assertIs(keep,mon.tracks["builtin"])
            mon.cycle(snap("p"))
            mon.cycle(None)
            self.assertEqual(mon.tracks["selected"].uid,"p")
            self.assertEqual(launch.call_count,6)

    def test_mix_and_handoff(self):
        self.part("screen-0001",100,4)
        self.part("builtin-0002",99.9,4.3,300)
        self.part("selected-0003",101,1,500)
        self.part("selected-0004",102.3,1.2,700)
        # A zeroed bluetooth stream must not erase the built-in track.
        with (self.run/"selected-0004.pcm").open("r+b") as f:
            f.seek(media.RATE)
            f.write(bytes(round(.3*2*media.RATE)))
        info = media.finalize(self.run)
        self.assertEqual(info["voiceSeconds"],{"builtin-0002":2.1,"selected-0003":1.0,"selected-0004":.9})
        self.assertFalse(info["warnings"])
        audio = subprocess.check_output(["ffmpeg","-v","error","-i",info["file"],"-ac","1",
                                         "-ar",str(media.RATE),"-f","s16le","-"])
        signal = array.array("h",audio)
        for at,hz in [(.5,300),(1.2,500),(2.05,300),(2.45,700),(2.83,300),(3.18,700),(3.7,300)]:
            samples = signal[round(at*media.RATE):round((at+.12)*media.RATE)]
            def amplitude(f):
                w = 2*math.pi*f/media.RATE
                x = sum(s*math.sin(w*i) for i,s in enumerate(samples))
                y = sum(s*math.cos(w*i) for i,s in enumerate(samples))
                return math.hypot(x,y)/len(samples)
            self.assertGreater(amplitude(900),500)
            self.assertGreater(amplitude(hz),1200)
            for absent in {300,500,700}-{hz}:
                self.assertLess(amplitude(absent),100)
        with self.assertRaises(FileExistsError):
            media.finalize(self.run)

    def test_recovery(self):
        self.part("screen-0001",10,1)
        self.part("screen-0002",12,1)
        self.part("backup-0003",10,3,width=144)
        self.part("builtin-0004",10,3,400)
        info = media.finalize(self.run)
        self.assertAlmostEqual(info["seconds"],3)
        self.assertIn("Used backup",info["warnings"][0])
        self.assertTrue((self.run/"backup-0003.mov").exists())

    def test_truncated_streams_and_silence(self):
        for short in ("audio", "video"):
            with self.subTest(short=short):
                self.run = Path(self.tmp.name) / short
                self.run.mkdir()
                self.part("screen-0001",0,3)
                self.part("backup-0002",0,3)
                self.part("builtin-0003",0,3,0)
                video = self.run/"screen-0001.mov"
                video.rename(self.run/"original.mov")
                media.ffmpeg("-i",self.run/"original.mov","-t","1","-i",self.run/"original.mov",
                             "-map","1:v" if short=="video" else "0:v",
                             "-map","1:a" if short=="audio" else "0:a","-c","copy",video)
                info = media.finalize(self.run)
                self.assertTrue(any("Used backup" in w for w in info["warnings"]))
                self.assertEqual(info["voiceSeconds"],{"silent":3.0})
                self.assertTrue(any("mic coverage" in w for w in info["warnings"]))
                for stream in media.probe(info["file"])["streams"]:
                    self.assertAlmostEqual(float(stream["duration"]), 3, delta=.15)

    def test_git_and_state_guards(self):
        root = record.prepare(self.run)
        session = root/"example"
        session.mkdir()
        monitor.atomic(root/"latest.json", {"name":"example"})
        monitor.atomic(session/"status.json", {"state":"recording","updated":time.time()})
        self.assertEqual(record.show(root)["state"],"interrupted")
        with record.lock(root):
            self.assertEqual(record.show(root)["state"],"recording")
            with self.assertRaises(RuntimeError), record.lock(root):
                self.fail("simultaneous lock")
            self.assertEqual(record.show(root,True)["state"],"stopping")
            self.assertTrue((session/"STOP").exists())
        (root/".git").mkdir()
        with self.assertRaises(RuntimeError):
            record.prepare(root/"bad")

if __name__ == "__main__":
    unittest.main(verbosity=2)
