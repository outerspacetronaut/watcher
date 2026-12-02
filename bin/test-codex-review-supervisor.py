#!/usr/bin/env python3
"""Real disposable Git/process supervision tests with a controlled adapter."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import codex_review_request as protocol
import codex_review_supervisor as supervisor


FAKE = '''import json,os,pathlib,signal,subprocess,sys,time
args=sys.argv[1:]
assert args[0]=='--agent' and args[1] in ('reviewer','usability')
context=pathlib.Path(args[args.index('--context-file')+1]).read_text()
sha=context.splitlines()[0].split(': ')[1]
assert '--output-format' in args
assert 'OPENAI_API_KEY' not in os.environ and 'CODEX_API_KEY' not in os.environ
assert not any(k.startswith('WATCHER_REVIEW_') for k in os.environ)
mode=os.environ.get('FAKE_MODE','ok')
if mode=='startup':
 print('failed to initialize in-process app-server client: Read-only file system',file=sys.stderr);sys.exit(30)
if mode in ('hang','descendant'):
 signal.signal(signal.SIGTERM,signal.SIG_IGN)
 if mode=='descendant':
  child=subprocess.Popen([sys.executable,'-c','import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); time.sleep(60)'])
  pathlib.Path(os.environ['PID_FILE']).write_text(str(child.pid))
 else:pathlib.Path(os.environ['PID_FILE']).write_text(str(os.getpid()))
 while True:time.sleep(.05)
if mode=='overflow':print('x'*400000);sys.exit(0)
if mode=='stderr':print('x'*100000,file=sys.stderr);sys.exit(0)
if mode=='closed':
 os.close(1);os.close(2);time.sleep(60)
if mode=='head':subprocess.run(['git','commit','--allow-empty','-qm','changed during review'],check=True)
if mode=='dirty':pathlib.Path('unexpected').write_text('changed')
result=dict(provider='codex',subtype='success',is_error=False,result='Reviewed '+sha+': '+('blocking' if mode=='blocking' else 'no blocking findings'),session_id='independent-session',codex_thread_id='independent-thread',transcript_path='/disposable-test/transcript.jsonl')
if mode=='missing':result.pop('codex_thread_id')
if mode=='stale':result['result']='Reviewed '+('d'*40)+': no blocking findings'
if mode=='failed':result.update(is_error=True,subtype='error_during_execution')
if mode=='malformed':print('not json')
else:print(json.dumps(result))
'''


class Reviews(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.checkout = self.root / 'checkout'
        self.checkout.mkdir()
        self.env = dict(os.environ, GIT_AUTHOR_NAME='test', GIT_COMMITTER_NAME='test',
                        GIT_AUTHOR_EMAIL='test@example.invalid', GIT_COMMITTER_EMAIL='test@example.invalid')
        self.git('init', '-q')
        self.git('commit', '--allow-empty', '-qm', 'fixture')
        self.sha = self.git('rev-parse', 'HEAD').strip()
        self.fake = self.root / 'adapter.py'
        self.fake.write_text(FAKE)
        self.launcher = [sys.executable, str(self.fake)]
        self.pidfile = self.root / 'worker.pid'
        self.request = protocol.decode_request(json.dumps(dict(version=1, run_id='a'*32,
            request_id='b'*32, role='reviewer', commit=self.sha,
            context={'text': 'Review this fixture.'}, images=[])).encode(), 'a'*32)

    def git(self, *args):
        return subprocess.run(['git', *args], cwd=self.checkout, env=self.env,
                              capture_output=True, text=True, check=True).stdout

    def run_review(self, mode='ok', timeout=3):
        env = dict(self.env, FAKE_MODE=mode, PID_FILE=str(self.pidfile),
                   OPENAI_API_KEY='synthetic-not-a-credential', CODEX_API_KEY='synthetic',
                   WATCHER_REVIEW_CHANNEL='synthetic-child-channel')
        return supervisor.execute_review(self.request, self.checkout,
                   launcher=self.launcher, parent_env=env, timeout=timeout)

    def stopped(self, pid):
        for _ in range(100):
            result = subprocess.run(['ps', '-o', 'stat=', '-p', str(pid)], capture_output=True, text=True)
            if not result.stdout.strip() or result.stdout.strip().startswith('Z'):
                return
            time.sleep(.02)
        self.fail('owned process is still running')

    def test_success_identity_and_blocking_verdict_preserved(self):
        result = self.run_review()
        self.assertEqual(result['commit'], self.sha)
        self.assertEqual(result['request_id'], 'b'*32)
        self.assertIn('no blocking findings', result['adapter_result']['result'])
        result = self.run_review('blocking')
        self.assertEqual(result['adapter_result']['result'], 'Reviewed '+self.sha+': blocking')

    def test_stale_head_before_launch_is_rejected(self):
        self.git('commit', '--allow-empty', '-qm', 'another head')
        with self.assertRaisesRegex(supervisor.ReviewError, 'HEAD'):
            self.run_review()

    def test_dirty_checkout_before_launch_is_rejected(self):
        (self.checkout/'dirty').write_text('preserve')
        with self.assertRaisesRegex(supervisor.ReviewError, 'uncommitted'):
            self.run_review()
        self.assertEqual((self.checkout/'dirty').read_text(), 'preserve')

    def test_head_and_dirty_changes_during_review_are_rejected(self):
        with self.assertRaisesRegex(supervisor.ReviewError, 'uncommitted'):
            self.run_review('dirty')
        (self.checkout/'unexpected').unlink()
        with self.assertRaisesRegex(supervisor.ReviewError, 'HEAD'):
            self.run_review('head')

    def test_startup_failure_never_becomes_a_verdict(self):
        with self.assertRaisesRegex(supervisor.ReviewError, 'exit successfully'):
            self.run_review('startup')
        self.assertEqual(self.run_review()['adapter_result']['subtype'], 'success')

    def test_missing_failed_malformed_or_wrong_head_results_fail_closed(self):
        for mode in ['missing', 'failed', 'malformed', 'stale']:
            with self.subTest(mode=mode), self.assertRaises(supervisor.ReviewError):
                self.run_review(mode)

    def test_stdout_and_stderr_are_bounded(self):
        for mode in ['overflow', 'stderr']:
            with self.subTest(mode=mode), self.assertRaisesRegex(supervisor.ReviewError, 'limit'):
                self.run_review(mode)

    def test_timeout_kills_ignoring_leader(self):
        with self.assertRaisesRegex(supervisor.ReviewError, 'deadline'):
            self.run_review('hang', timeout=.25)
        self.stopped(int(self.pidfile.read_text()))

    def test_timeout_kills_ordinary_descendant_group(self):
        with self.assertRaisesRegex(supervisor.ReviewError, 'deadline'):
            self.run_review('descendant', timeout=.25)
        self.stopped(int(self.pidfile.read_text()))

    def test_closed_pipes_do_not_remove_deadline(self):
        with self.assertRaisesRegex(supervisor.ReviewError, 'deadline'):
            self.run_review('closed', timeout=.2)

    def test_invalid_timeouts_fail_before_launch(self):
        for value in [True, 0, -1, float('inf'), float('nan'), 1801]:
            with self.subTest(value=value), self.assertRaises(supervisor.ReviewError):
                self.run_review(timeout=value)

    def test_nonowner_thread_is_rejected(self):
        errors = []
        def work():
            try:self.run_review()
            except supervisor.ReviewError as e:errors.append(str(e))
        t=threading.Thread(target=work);t.start();t.join(2)
        self.assertEqual(errors, ['review supervisor requires owning main thread'])

    def test_parent_sigterm_cleans_actual_review_group(self):
        wrapper = self.root/'parent.py'
        wrapper.write_text('import sys,json\nsys.path.insert(0,'+repr(str(Path(__file__).resolve().parent))+')\nimport codex_review_supervisor as s\nfrom codex_review_request import ReviewRequest\ns.execute_review(ReviewRequest(**json.loads(sys.argv[1])),sys.argv[2],launcher=json.loads(sys.argv[3]))\n')
        env=dict(self.env,FAKE_MODE='descendant',PID_FILE=str(self.pidfile))
        proc=subprocess.Popen([sys.executable,str(wrapper),json.dumps(self.request.__dict__),str(self.checkout),json.dumps(self.launcher)],env=env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        try:
            until=time.monotonic()+3
            while not self.pidfile.exists() and time.monotonic()<until:time.sleep(.02)
            self.assertTrue(self.pidfile.exists())
            proc.send_signal(signal.SIGTERM)
            self.assertNotEqual(proc.wait(timeout=5),0)
            self.stopped(int(self.pidfile.read_text()))
        finally:
            if proc.poll() is None:proc.kill();proc.wait()

    def test_signal_between_actual_spawn_and_assignment_cannot_leak(self):
        original = subprocess.Popen
        spawned = []
        def interrupted_spawn(*args, **kwargs):
            proc = original(*args, **kwargs)
            spawned.append(proc)
            os.kill(os.getpid(), signal.SIGTERM)
            return proc
        try:
            with mock.patch.object(supervisor.subprocess, 'Popen', interrupted_spawn):
                with self.assertRaisesRegex(supervisor.ReviewError, 'interrupted'):
                    supervisor._capture([sys.executable, '-c', 'import time; time.sleep(60)'],
                                        self.root, self.env, time.monotonic()+3)
            self.assertEqual(len(spawned), 1)
            self.stopped(spawned[0].pid)
            self.assertIsNotNone(spawned[0].returncode)
        finally:
            for proc in spawned:
                if proc.returncode is None:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()


if __name__ == '__main__':
    unittest.main()
