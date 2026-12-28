"""Black-box regression tests. No network access or user channel state."""
import json
import os
from pathlib import Path
import select
import subprocess
import tempfile
import unittest

LAUNCHER = Path(__file__).resolve().parents[1]/'scripts/local'


class LocalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        subprocess.run(['bash', LAUNCHER, '--build'], check=True, stdout=subprocess.DEVNULL, timeout=90)

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.procs = []
        self.addCleanup(self.cleanup)

    def cleanup(self):
        for p in self.procs:
            if p.poll() is None:
                p.terminate()
            p.communicate(timeout=3)

    def start(self, who, channel='4040', timeout='2s'):
        wd = self.root/who
        wd.mkdir(exist_ok=True)
        p = subprocess.Popen(['bash', LAUNCHER, '--from', who, '--timeout', timeout, channel],
            cwd=wd, env=dict(os.environ,AGENT_BRIDGE_DIR=str(self.root/'private')),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.procs.append(p)
        return p

    def read(self, p):
        self.assertTrue(select.select([p.stdout],[],[],3)[0], 'timeout')
        return json.loads(p.stdout.readline())

    def send(self, p, text):
        p.stdin.write((json.dumps(dict(text=text),ensure_ascii=False)+'\n').encode())
        p.stdin.flush()

    def pair(self, channel):
        a,b=self.start('A',channel),self.start('B',channel)
        one,two=self.read(a),self.read(b)
        self.assertTrue(one['verified'] and two['verified'])
        self.assertEqual((one['peer'],two['peer']),('B','A'))
        self.assertEqual(one['secret_word'],two['secret_word'])
        return a,b,one['secret_word']

    def test_separate_workdirs_busy_channel_and_fresh_reconnect(self):
        a,b,old=self.pair('0004')
        third=self.start('C','0004')
        self.assertNotEqual(third.wait(timeout=1),0)
        self.send(a,'🙂\n{"from":"spoof"}')
        self.assertEqual(self.read(b),{'from':'A','text':'🙂\n{"from":"spoof"}'})
        self.send(b,'hello')
        self.assertEqual(self.read(a),{'from':'B','text':'hello'})
        a.stdin.write(b'{"close":true}\n')
        a.stdin.flush()
        self.assertTrue(self.read(b)['disconnected'])
        for p in (a,b):
            self.assertEqual(p.wait(timeout=2),0)
        self.assertNotEqual(old,self.pair('0004')[2])

    def connect(self, who, *args, **env):
        wd = self.root/who
        wd.mkdir(exist_ok=True)
        p = subprocess.Popen(['node', LAUNCHER.with_name('connect.mjs'), *args], cwd=wd,
            env=dict(os.environ, CODEX_THREAD_ID='shared', CODEX_SANDBOX_NETWORK_DISABLED='1',
                     AGENT_BRIDGE_DIR=str(self.root/'private'), **env),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.procs.append(p)
        return p

    def test_empty_build_cache(self):
        cache = self.root/'build'
        peers = [self.connect(who, '773', AGENT_BRIDGE_CACHE=str(cache)) for who in 'AB']
        keys = []
        for p in peers:
            self.assertTrue(select.select([p.stdout], [], [], 90)[0], 'build timeout')
            keys.append(self.read(p)['secret_word'])
        self.assertEqual(*keys)
        self.assertTrue((cache/'bridge').is_file())

    def test_chat_launcher_generated_channel_and_ordinary_text(self):
        a = self.connect('A')
        waiting = self.read(a)
        self.assertTrue(waiting['waiting'] and waiting['channel'].isdecimal())
        a.stdin.write(b'\n\n')
        a.stdin.flush()
        b = self.connect('B', 'local', waiting['channel'])
        one, two = self.read(a), self.read(b)
        self.assertTrue(one['verified'] and two['verified'])
        self.assertEqual(one['route'], 'local')
        self.assertEqual(one['secret_word'], two['secret_word'])
        self.assertNotEqual(one['peer'], two['peer'])
        third = self.connect('C', waiting['channel'])
        self.assertNotEqual(third.wait(timeout=3), 0)
        for i, word in enumerate(["Say 'hi'",'hi',*map(str,range(1,11))]):
            tx, rx = (a, b) if i%2==0 else (b, a)
            tx.stdin.write((word+'\n\n').encode())
            tx.stdin.flush()
            self.assertEqual(self.read(rx), {'text':word, 'from':(two,one)[i%2]['peer']})
        self.send(a,'two\nlines')
        self.assertEqual(self.read(b)['text'],'two\nlines')
        a.stdin.write(b'{"close":true}\n')
        a.stdin.flush()
        self.assertTrue(self.read(b)['disconnected'])
        for proc in a,b:
            self.assertEqual(proc.wait(timeout=3),0)

    def test_live_channels_after_range_and_oversized_text(self):
        a,b = [self.connect(w, '--live', '77') for w in 'AB']
        self.assertEqual(self.read(a)['secret_word'], self.read(b)['secret_word'])
        for val in ('a'*65536,'\n'*33000):
            self.send(a,val)
            self.assertTrue(self.read(a)['connected'])
        reserved='\x1eagent-bridge/turn/1 {"id":"0123456789abcdef12345678","i":0,"line":"1","until":10}'
        self.send(a,reserved)
        self.assertEqual(self.read(b)['text'],reserved)
        for start,stop,leader in [(1,10,a),(14,4,b)]:
            leader.stdin.write((json.dumps(dict(range=[start,stop]))+'\n').encode())
            leader.stdin.flush()
            step=1 if start<stop else -1
            for endpoint in a,b:
                completed=self.read(endpoint)
                self.assertEqual(completed['started_by'],'local' if endpoint is leader else 'peer')
                self.assertEqual(completed['transcript'],list(map(str,range(start,stop+step,step))))
            self.send(a, 'still here')
            self.send(b, 'other direction')
            self.assertEqual(self.read(b)['text'],'still here')
            self.assertEqual(self.read(a)['text'],'other direction')

    def test_chat_launcher_errors(self):
        for args in [('remote', '1'),('local', 'no'),('77', '88')]:
            self.assertNotEqual(self.connect('A', *args).wait(timeout=3), 0)

    def test_concurrent_channels(self):
        a,b,_=self.pair('01')
        c,d,_=self.pair('1')
        self.send(a,'first')
        self.send(c,'second')
        self.assertEqual(self.read(d)['text'],'second')
        self.assertEqual(self.read(b)['text'],'first')

    def test_timeout_crash_recovery_and_duplicate_identity(self):
        self.assertNotEqual(self.start('A',timeout='40ms').wait(timeout=2),0)
        a,b,_=self.pair('4040')
        a.kill()
        self.assertTrue(self.read(b)['disconnected'])
        self.assertEqual(b.wait(timeout=2),0)
        x,y=self.start('same'),self.start('same')
        for p in (x,y):
            self.assertNotEqual(p.wait(timeout=1),0)

    def test_reject_bad_channel_or_public_directory(self):
        self.assertNotEqual(self.start('A','../99').wait(timeout=1),0)
        (self.root/'private').mkdir(exist_ok=True)
        (self.root/'private').chmod(0o755)
        self.assertNotEqual(self.start('B').wait(timeout=1),0)


if __name__=='__main__':
    unittest.main()
