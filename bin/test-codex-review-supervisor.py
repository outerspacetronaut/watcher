#!/usr/bin/env python3
"""Real disposable Git/process supervision tests with a controlled adapter."""
import json
import base64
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
assert os.environ.get('GIT_NO_REPLACE_OBJECTS')=='1'
mode=os.environ.get('FAKE_MODE','ok')
if mode=='images':
 paths=[pathlib.Path(args[i+1]).name for i,x in enumerate(args) if x=='--image']
 roles=[args[i+1] for i,x in enumerate(args) if x=='--image-role']
 assert paths==['screenshot-0-after.png','screenshot-1-before.png'],paths
 assert roles==['after','before'],roles
if mode=='startup':
 print('failed to initialize in-process app-server client: Read-only file system',file=sys.stderr);sys.exit(30)
if mode=='runtime_json_error':
 print(json.dumps(dict(provider='codex',subtype='error_during_execution',is_error=True,
  error='Authorization: Bearer synthetic-bearer-secret; Authorization: Basic synthetic-basic-secret; github_pat_'+('x'*24)+' token: private-value; \u001b[31m subtype=success',
  result='must not be copied')))
 print('stderr must remain hash-only',file=sys.stderr);sys.exit(31)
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

    def test_usability_provenance_survives_private_snapshot_and_child_arguments(self):
        image='iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+j9N8AAAAASUVORK5CYII='
        self.request=protocol.decode_request(json.dumps(dict(version=2,run_id='a'*32,request_id='b'*32,
            role='usability',commit=self.sha,context=dict(ask='Show count',you_get='Visible count'),
            images=[image,image],image_roles=['after','before'])).encode(),'a'*32)
        self.assertEqual(self.run_review('images')['adapter_result']['subtype'],'success')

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

    def test_runtime_failure_retains_only_bounded_redacted_diagnostic(self):
        with self.assertRaises(supervisor.ReviewError) as raised:
            self.run_review('runtime_json_error')
        message=str(raised.exception)
        self.assertIn('status 31',message)
        self.assertIsNone(raised.exception.__cause__)
        self.assertEqual(raised.exception.exit_status,31)
        diagnostic=json.loads(message.split(';runtime_diagnostic=',1)[1])
        self.assertEqual(diagnostic['subtype'],'error_during_execution')
        self.assertIn('authorization=[REDACTED]',diagnostic['error'])
        self.assertIn('token=[REDACTED]',diagnostic['error'])
        self.assertNotIn('synthetic-bearer-secret',diagnostic['error'])
        self.assertNotIn('synthetic-basic-secret',diagnostic['error'])
        self.assertNotIn('github_pat_',diagnostic['error'])
        self.assertNotIn('private-value',diagnostic['error'])
        self.assertNotIn('\x1b',diagnostic['error'])
        self.assertIn('stdout_sha256',diagnostic)
        self.assertIn('stderr_sha256',diagnostic)
        self.assertNotIn('must not be copied',message)
        self.assertNotIn('stderr must remain hash-only',message)

    def test_runtime_failure_redacts_quoted_authorization_value(self):
        wire=json.dumps({
            'is_error':True,
            'error':'Authorization="Digest synthetic-quoted-secret"; helper unavailable',
        }).encode()
        diagnostic=json.loads(supervisor._runtime_failure_summary(wire,b''))
        self.assertEqual(diagnostic['error'],
                         'authorization=[REDACTED]; helper unavailable')
        self.assertNotIn('synthetic-quoted-secret',diagnostic['error'])

    def test_runtime_failure_duplicate_json_keeps_hashes_only(self):
        diagnostic=json.loads(supervisor._runtime_failure_summary(
            b'{"is_error":true,"is_error":true,"error":"not retained"}',b''))
        self.assertEqual(set(diagnostic),
            {'stdout_bytes','stdout_sha256','stderr_bytes','stderr_sha256'})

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

    def test_repository_fsmonitor_config_never_executes_in_parent(self):
        hook=self.root/'unsafe-hook'
        hook.write_text('#!/bin/sh\ntouch "'+str(self.pidfile)+'"\n')
        hook.chmod(0o755)
        self.git('config','core.fsmonitor',str(hook))
        self.assertEqual(self.run_review()['commit'],self.sha)
        self.assertFalse(self.pidfile.exists())

    def test_clean_filter_cannot_execute_or_hide_dirty_source(self):
        (self.checkout/'tracked.txt').write_text('original\n')
        (self.checkout/'.gitattributes').write_text('tracked.txt filter=untrusted\n')
        self.git('add','.');self.git('commit','-qm','tracked source')
        self.sha=self.git('rev-parse','HEAD').strip()
        self.request=protocol.ReviewRequest(**dict(self.request.__dict__,commit=self.sha))
        hook=self.root/'unsafe-filter'
        hook.write_text('#!/bin/sh\ntouch "'+str(self.pidfile)+'"\nprintf "original\\n"\n')
        hook.chmod(0o755)
        self.git('config','filter.untrusted.clean',str(hook))
        (self.checkout/'tracked.txt').write_text('modified source\n')
        with self.assertRaisesRegex(supervisor.ReviewError,'uncommitted'):
            self.run_review()
        self.assertFalse(self.pidfile.exists())

    def test_replace_refs_cannot_bind_review_to_different_source_tree(self):
        source=self.checkout/'source.txt';source.write_text('submitted source\n')
        self.git('add','.');self.git('commit','-qm','submitted tree')
        self.sha=self.git('rev-parse','HEAD').strip()
        self.request=protocol.ReviewRequest(**dict(self.request.__dict__,commit=self.sha))
        source.write_text('substituted source\n')
        self.git('add','.');self.git('commit','-qm','replacement tree')
        replacement=self.git('rev-parse','HEAD').strip()
        self.git('update-ref','HEAD',self.sha)
        self.git('replace',self.sha,replacement)
        self.assertEqual(self.git('status','--porcelain'),'')
        with self.assertRaisesRegex(supervisor.ReviewError,'uncommitted'):
            self.run_review()

    def test_linked_metadata_and_gitlink_fixtures_fail_closed(self):
        original=self.checkout/'.git';saved=self.root/'saved-git'
        original.rename(saved);original.symlink_to(saved,target_is_directory=True)
        with self.assertRaises(supervisor.ReviewError):self.run_review()
        original.unlink();saved.rename(original)
        self.git('update-index','--add','--cacheinfo','160000,'+self.sha+',submodule')
        self.git('commit','-qm','gitlink')
        sha=self.git('rev-parse','HEAD').strip()
        request=protocol.ReviewRequest(**dict(self.request.__dict__,commit=sha))
        with self.assertRaises(supervisor.ReviewError):
            supervisor.execute_review(request,self.checkout,launcher=self.launcher,parent_env=self.env)

    def linked_checkout(self):
        main = self.checkout
        checkout = main.parent / (main.name + '-worktrees') / 'card-qualification'
        self.git('worktree', 'add', '-b', 'card-qualification', str(checkout))
        self.checkout = checkout
        self.env['WATCHER_CODEX_LINKED_WORKTREES'] = '1'
        return main, main / '.git/worktrees/card-qualification'

    def test_default_linked_worktree_uses_own_head_index_and_shared_objects(self):
        main, metadata = self.linked_checkout()
        (self.checkout / 'source.txt').write_text('card source\n')
        self.git('add', '.'); self.git('commit', '-qm', 'card source')
        self.sha = self.git('rev-parse', 'HEAD').strip()
        self.request = protocol.ReviewRequest(**dict(self.request.__dict__, commit=self.sha))
        # The main checkout deliberately has a different HEAD and dirty files.
        (main / 'main-only').write_text('separate checkout')
        with mock.patch.dict(os.environ, WATCHER_CODEX_LINKED_WORKTREES='1'):
            result = self.run_review()
            self.assertEqual(result['commit'], self.sha)
            (self.checkout / 'source.txt').write_text('uncommitted card change\n')
            with self.assertRaisesRegex(supervisor.ReviewError, 'uncommitted'):
                self.run_review()

    def test_linked_worktree_is_opt_in_and_reciprocal_paths_are_required(self):
        main, metadata = self.linked_checkout()
        with mock.patch.dict(os.environ, WATCHER_CODEX_LINKED_WORKTREES='0'):
            with self.assertRaises(supervisor.ReviewError): self.run_review()
        with mock.patch.dict(os.environ, WATCHER_CODEX_LINKED_WORKTREES='1'):
            for name, bad in [('commondir', '../../elsewhere\n'),
                              ('gitdir', str(main / '.git') + '\n')]:
                path = metadata / name; original = path.read_bytes()
                try:
                    path.write_text(bad)
                    with self.assertRaises(supervisor.ReviewError): self.run_review()
                finally:
                    path.write_bytes(original)
            pointer = self.checkout / '.git'; original = pointer.read_bytes()
            pointer.write_text('gitdir: ' + str(main / '.git') + '\n')
            with self.assertRaises(supervisor.ReviewError): self.run_review()
            pointer.write_bytes(original)
            common = main / '.git'; saved = main / 'saved-metadata'
            common.rename(saved); common.symlink_to(saved, target_is_directory=True)
            try:
                with self.assertRaises(supervisor.ReviewError): self.run_review()
            finally:
                common.unlink(); saved.rename(common)

    def test_linked_worktree_never_reads_common_or_worktree_config(self):
        main, metadata = self.linked_checkout()
        hook = self.root / 'config-canary'
        include = self.root / 'host-config'
        include.write_text('[core]\nfsmonitor = ' + str(hook) + '\n')
        hook.write_text('#!/bin/sh\ntouch "' + str(self.pidfile) + '"\n')
        hook.chmod(0o755)
        subprocess.run(['git', '-C', str(main), 'config', 'extensions.worktreeConfig', 'true'],
                       env=self.env, check=True)
        (metadata / 'config.worktree').write_text('[include]\npath = ' + str(include) + '\n')
        with (main / '.git/config').open('a') as stream:
            stream.write('[include]\npath = ' + str(include) + '\n')
        with mock.patch.dict(os.environ, WATCHER_CODEX_LINKED_WORKTREES='1'):
            self.assertEqual(self.run_review()['commit'], self.sha)
        self.assertFalse(self.pidfile.exists())

    def test_linked_packed_branch_refs_bind_helper_and_parent_to_same_head(self):
        from codex_review_git import git_head, git_write_roots
        main, metadata = self.linked_checkout()
        self.git('pack-refs', '--all', '--prune')
        self.assertFalse((main / '.git/refs/heads/card-qualification').exists())
        with mock.patch.dict(os.environ, WATCHER_CODEX_LINKED_WORKTREES='1'):
            self.assertEqual(git_head(self.checkout), self.sha)
            self.assertEqual(self.run_review()['commit'], self.sha)
            self.assertEqual(git_write_roots(self.checkout),
                             [str(self.checkout.parent), str(main / '.git'), str(metadata)])
            self.assertNotIn(str(main), git_write_roots(self.checkout))
            self.assertNotIn(str(main.parent), git_write_roots(self.checkout))
            self.assertNotIn(str(metadata.parent / 'another-card'), git_write_roots(self.checkout))

    def test_linked_pointer_bounds_and_symlinked_ancestors_fail_closed(self):
        main, metadata = self.linked_checkout()
        pointer = self.checkout / '.git'; original = pointer.read_bytes()
        with mock.patch.dict(os.environ, WATCHER_CODEX_LINKED_WORKTREES='1'):
            for bad in (b'gitdir: /outside/fixture\n', b'x' * 4097):
                try:
                    pointer.write_bytes(bad)
                    with self.assertRaises(supervisor.ReviewError): self.run_review()
                finally:
                    pointer.write_bytes(original)
            saved = self.root / 'saved-main'
            main.rename(saved); main.symlink_to(saved, target_is_directory=True)
            try:
                with self.assertRaises(supervisor.ReviewError): self.run_review()
            finally:
                main.unlink(); saved.rename(main)

    def test_linked_checkout_ancestor_symlink_is_not_resolved_before_validation(self):
        main, metadata = self.linked_checkout()
        actual = self.checkout
        alias = self.root / 'fixture-alias'
        alias.symlink_to(self.root, target_is_directory=True)
        self.checkout = alias / actual.relative_to(self.root)
        with mock.patch.dict(os.environ, WATCHER_CODEX_LINKED_WORKTREES='1'):
            with self.assertRaises(supervisor.ReviewError): self.run_review()

    def test_linked_metadata_changes_during_read_and_expired_deadline_fail_closed(self):
        import codex_review_git as metadata_module
        _main, metadata = self.linked_checkout()
        original_read = os.read
        changed = [False]
        def mutate(fd, size):
            data = original_read(fd, size)
            if data.startswith(b'gitdir: ') and not changed[0]:
                changed[0] = True
                with (self.checkout / '.git').open('ab') as stream: stream.write(b'changed')
            return data
        with mock.patch.dict(os.environ, WATCHER_CODEX_LINKED_WORKTREES='1'):
            with mock.patch.object(metadata_module.os, 'read', side_effect=mutate):
                with self.assertRaises(ValueError): metadata_module.git_head(self.checkout)
            self.assertTrue(changed[0])
            with self.assertRaisesRegex(ValueError, 'deadline'):
                metadata_module.git_head(self.checkout, time.monotonic() - 1)

    def test_only_exact_trusted_regular_prompt_copies_are_allowed(self):
        home=self.root/'release';(home/'agents').mkdir(parents=True)
        (home/'agents/reviewer.md').write_text('Trusted reviewer contract')
        directory=self.checkout/'.claude/agents';directory.mkdir(parents=True)
        prompt=directory/'reviewer.md';prompt.write_text('Trusted reviewer contract')
        with mock.patch.dict(self.env,{'WATCHER_HOME':str(home)}):
            self.assertEqual(self.run_review()['commit'],self.sha)
            prompt.write_text('Modified review contract')
            with self.assertRaisesRegex(supervisor.ReviewError,'prompt copies'):self.run_review()
            prompt.unlink();prompt.symlink_to(home/'agents/reviewer.md')
            with self.assertRaisesRegex(supervisor.ReviewError,'prompt copies'):self.run_review()
            prompt.unlink();prompt.write_text('Trusted reviewer contract')
            (directory/'unrelated.txt').write_text('preserve')
            with self.assertRaisesRegex(supervisor.ReviewError,'uncommitted'):self.run_review()

    def test_trusted_large_command_copy_does_not_relax_other_inputs(self):
        home=self.root/'release';(home/'commands').mkdir(parents=True)
        text='Retained command\n'+'x'*(70*1024)
        (home/'commands/watch.md').write_text(text)
        directory=self.checkout/'.claude/commands';directory.mkdir(parents=True)
        (directory/'watch.md').write_text(text)
        with mock.patch.dict(self.env,{'WATCHER_HOME':str(home)}):
            self.assertEqual(self.run_review()['commit'],self.sha)
            text='x'*(128*1024+1)
            (home/'commands/watch.md').write_text(text);(directory/'watch.md').write_text(text)
            with self.assertRaisesRegex(supervisor.ReviewError,'prompt copies'):self.run_review()

    def test_object_maintenance_bookkeeping_is_not_source_identity(self):
        (self.checkout/'.git/objects/maintenance.lock').write_text('owned fixture bookkeeping')
        self.assertEqual(self.run_review()['commit'],self.sha)
        self.git('commit','--allow-empty','-qm','stale submitted head')
        with self.assertRaisesRegex(supervisor.ReviewError,'HEAD'):
            self.run_review()

    def slow_git(self):
        directory=self.root/'slow-bin';directory.mkdir()
        executable=directory/'git'
        executable.write_text('#!'+sys.executable+'\nimport os,pathlib,time\npathlib.Path('+repr(str(self.pidfile))+').write_text(str(os.getpid()))\ntime.sleep(5)\n')
        executable.chmod(0o755)
        return str(directory)+os.pathsep+os.environ.get('PATH','')

    def test_git_identity_checks_share_the_actual_review_deadline(self):
        path=self.slow_git();started=time.monotonic()
        with mock.patch.dict(os.environ,{'PATH':path}):
            with self.assertRaises(supervisor.ReviewError):self.run_review(timeout=.2)
        self.assertLess(time.monotonic()-started,1.5)
        self.assertTrue(self.pidfile.exists());self.stopped(int(self.pidfile.read_text()))

    def test_builder_cancellation_interrupts_slow_git_check(self):
        path=self.slow_git();started=time.monotonic()
        def cancelled():
            if self.pidfile.exists():raise InterruptedError('owning builder exited')
        with mock.patch.dict(os.environ,{'PATH':path}):
            with self.assertRaisesRegex(InterruptedError,'builder exited'):
                supervisor.execute_review(self.request,self.checkout,launcher=self.launcher,
                    parent_env=self.env,timeout=3,cancel=cancelled)
        self.assertLess(time.monotonic()-started,1.5)
        self.stopped(int(self.pidfile.read_text()))


if __name__ == '__main__':
    unittest.main()
