#!/usr/bin/env python3
"""Integrated real parent/helper processes with controlled Codex, no model/network."""
import base64
import json
import importlib.util
import hashlib
import os
from pathlib import Path
import signal
import resource
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from codex_review_bridge import ParentReviewLoop, snapshot

BIN = Path(__file__).resolve().parent
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+j9N8AAAAASUVORK5CYII=')
FAKE = r'''import json,os,pathlib,re,subprocess,sys,time,uuid
root=pathlib.Path(os.environ['FAKE_ROOT']);prompt=sys.stdin.read();args=sys.argv[1:]
os.chdir(args[args.index('--cd')+1])
mode=os.environ.get('FAKE_BRIDGE_MODE','ok');review='You are an independent ' in prompt
with (root/'trace.jsonl').open('a') as f:f.write(json.dumps(dict(kind='review' if review else 'builder',pid=os.getpid(),args=args,cwd=os.getcwd()))+'\n')
if mode in ('apps_deny','apps_deny_usability'):
 # Model the native apps default as enabled. Exercise the real parent/helper
 # process path with a policy canary, never an actual connected-device action.
 apps=True
 for i,arg in enumerate(args[:-1]):
  if arg in ('-c','--config') and args[i+1].startswith('features.apps='):
   apps=args[i+1].split('=',1)[1]!='false'
 if apps:
  print('connected-app tools remain enabled',file=sys.stderr);sys.exit(41)
def emit(x):print(json.dumps(x),flush=True)
if review and 'independent usability' in prompt and args.count('--skip-git-repo-check')!=1:
 print("error: '--skip-git-repo-check' cannot be used multiple times",file=sys.stderr);sys.exit(2)
emit(dict(type='thread.started',thread_id='review-thread' if review else 'builder-thread'))
if review:
 if os.environ.get('SIMULATE_NESTED_READONLY'):
  print('failed to initialize in-process app-server client: Read-only file system',file=sys.stderr);sys.exit(30)
 assert args[args.index('--sandbox')+1]=='read-only'
 assert '--ignore-user-config' in args
 assert not any(k.startswith('WATCHER_REVIEW_') for k in os.environ)
 if mode=='browser_reserve_timeout':
  import fcntl,stat
  sys.path.insert(0,os.environ['RUNNER_BIN'])
  from codex_browser_pipe import directory,endpoint,write_frame,read_frame
  channel=directory(os.environ['WATCHER_BROWSER_CHANNEL'])
  lock=endpoint(channel,'access.lock',os.O_RDONLY,stat.S_ISREG);fcntl.flock(lock,fcntl.LOCK_EX)
  incoming=endpoint(channel,'response',os.O_RDONLY,stat.S_ISFIFO)
  outgoing=endpoint(channel,'request',os.O_WRONLY,stat.S_ISFIFO)
  deadline=time.monotonic()+10
  write_frame(outgoing,dict(version=1,run_id=os.environ['WATCHER_BROWSER_RUN_ID'],type='reserve'),4096,deadline)
  read_frame(incoming,3*1024*1024,deadline)
  (root/'review-reserved').write_text('ready')
  time.sleep(60)
 if mode in ('browser_review','browser_review_slow'):
  assert 'WATCHER_BROWSER_TRACE_LOG' not in os.environ
  probe=subprocess.run([sys.executable,str(pathlib.Path(os.environ['RUNNER_BIN'])/'browse.py'),'check','file://'+os.environ['WATCHER_BROWSER_CHECKOUT']+'/site/index.html','--width','390','--height','844','--settle','0'],capture_output=True,text=True,timeout=4)
  assert probe.returncode==1 and 'real JS failure' in probe.stderr,probe
 if mode=='review_hang':time.sleep(60)
 if mode=='review_fail':emit(dict(type='turn.failed',error={'message':'fixture review failure'}));sys.exit(1)
 sha=re.search(r'Requested exact commit: ([0-9a-f]{40})',prompt).group(1)
 if mode=='review_stale':sha='d'*40
 text='Reviewed '+sha+': '+('blocking' if mode=='blocking' else 'no blocking findings')
 if 'independent usability' in prompt:
  assert 'features.shell_tool=false' in args
  assert '--image' in args and os.getcwd()!=str(root/'worktree')
  assert '--image-role' not in args
  if mode=='usability_labeled':
   assert '1. AFTER: proposed current commit' in prompt and '2. BEFORE: existing baseline/live page' in prompt
   paths=[pathlib.Path(args[i+1]).name for i,x in enumerate(args) if x=='--image']
   assert paths==['screenshot-0-after.png','screenshot-1-before.png'],paths
else:
 if mode=='browser_defer':
  probe=subprocess.run([sys.executable,str(pathlib.Path(os.environ['RUNNER_BIN'])/'browse.py'),'check','file://'+os.environ['WATCHER_BROWSER_CHECKOUT']+'/site/index.html','--settle','0'],capture_output=True,text=True,timeout=4)
  time.sleep(60)
 if mode=='work_limit':
  for i in range(1,9):
   if i==2:(root/'partial-stage').write_text('Building')
   if i==3:(root/'partial-findings').write_text('case-a: 41')
   emit(dict(type='item.started',item=dict(id='work-'+str(i),type='command_execution',command='fixture work')))
   time.sleep(.06)
  time.sleep(60)
 if mode=='closed_builder_pipe':os.close(1);time.sleep(.75);sys.exit(0)
 if mode=='builder_hang':time.sleep(60)
 if mode=='invalid_requests':
  sys.path.insert(0,os.environ['RUNNER_BIN']);from codex_review_mailbox import ReviewMailbox
  with ReviewMailbox(os.environ['WATCHER_REVIEW_MAILBOX'],os.environ['WATCHER_REVIEW_RUN_ID']) as m:
   for i in range(4):m.publish_request(uuid.uuid4().hex,b'{}')
  time.sleep(60)
 role='usability' if mode in ('usability','usability_labeled','usability_unlabeled_multi','apps_deny_usability') else 'reviewer'
 context=root/'context.txt';context.write_text(json.dumps({'ask':'Show alert','you_get':'Visible alert'}) if role=='usability' else 'Review the fixture exact head and verification.')
 command=[sys.executable,str(pathlib.Path(os.environ['RUNNER_BIN'])/'codex-runner.py'),'--agent',role,'--context-file',str(context),'--output-format','json']
 if role=='usability':
  image=root/'image.png';image.write_bytes(__import__('base64').b64decode(os.environ['PNG']));command+=['--image',str(image)]
  if mode in ('usability_labeled','usability_unlabeled_multi'):
   baseline=root/'before.png';baseline.write_bytes(image.read_bytes())
   if mode=='usability_labeled':command+=['--image-role','after']
   command+=['--image',str(baseline)]
   if mode=='usability_labeled':command+=['--image-role','before']
 if mode=='too_many_images':command+=sum([['--image',str(root/'absent.png')] for _ in range(5)],[])
 child_env=dict(os.environ,SIMULATE_NESTED_READONLY='1')
 if mode=='different_tmpdir':
  other=root/'sandbox-tmp';other.mkdir();child_env['TMPDIR']=str(other)
 if mode=='builder_exits':
  child=subprocess.Popen(command,env=child_env,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
  until=time.monotonic()+3
  while not list(pathlib.Path(os.environ['WATCHER_REVIEW_MAILBOX']).glob('*.request')) and time.monotonic()<until:time.sleep(.01)
  sys.exit(0)
 p=subprocess.run(command,env=child_env,capture_output=True,text=True,timeout=10)
 text=json.dumps(dict(helper_rc=p.returncode,helper_stdout=p.stdout,helper_stderr=p.stderr))
 if mode=='browser_reserve_timeout':
  probe=subprocess.run([sys.executable,str(pathlib.Path(os.environ['RUNNER_BIN'])/'browse.py'),'check','file://'+str(pathlib.Path.cwd()/'site/index.html')],capture_output=True,text=True,timeout=2)
  text=json.dumps(dict(helper_rc=p.returncode,browser_after_rc=probe.returncode))
emit(dict(type='item.completed',item=dict(type='agent_message',text=text)))
emit(dict(type='turn.completed',usage=dict(input_tokens=10,cached_input_tokens=0,output_tokens=5)))
'''


class BridgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix='watcher-bridge-test-')
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.checkout=self.root/'worktree';self.checkout.mkdir()
        self.home=self.root/'home'
        for name in ['commands','agents']:(self.home/name).mkdir(parents=True)
        (self.home/'commands/watch.md').write_text('Work on $ARGUMENTS. Preserve every gate.')
        (self.home/'agents/reviewer.md').write_text('Return a verdict for the exact requested commit.')
        (self.home/'agents/usability.md').write_text('Only inspect ask, You get and pictures; return exact commit verdict.')
        self.env=dict(os.environ,WATCHER_HOME=str(self.home),FAKE_ROOT=str(self.root),
            RUNNER_BIN=str(BIN),WATCHER_CODEX_REVIEW_BRIDGE='1',WATCHER_CODEX_REVIEW_ROOT=str(self.root),
            WATCHER_CODEX_SANDBOX='workspace-write',
            WATCHER_CODEX_BRIDGE_SECONDS='20',WATCHER_CODEX_REVIEW_SECONDS='3',
            CLAUDE_PROJECTS_DIR=str(self.root/'transcripts'),PNG=base64.b64encode(PNG).decode(),
            GIT_AUTHOR_NAME='fixture',GIT_COMMITTER_NAME='fixture',
            GIT_AUTHOR_EMAIL='test@example.invalid',GIT_COMMITTER_EMAIL='test@example.invalid')
        self.stub=self.root/'codex';self.stub.write_text('#!'+sys.executable+'\n'+FAKE);self.stub.chmod(0o755)
        self.env['WATCHER_CODEX']=str(self.stub)
        for key in ['WATCHER_REVIEW_MAILBOX','WATCHER_REVIEW_RUN_ID','WATCHER_REVIEW_DEADLINE','WATCHER_CODEX_MODEL']:
            self.env.pop(key,None)
        for command in [['init','-q'],['commit','--allow-empty','-qm','fixture']]:
            subprocess.run(['git',*command],cwd=self.checkout,env=self.env,check=True,capture_output=True)
        self.sha=subprocess.run(['git','rev-parse','HEAD'],cwd=self.checkout,capture_output=True,text=True,check=True).stdout.strip()

    def invoke(self,mode='ok',runner_args=(),**updates):
        return subprocess.run([sys.executable,str(BIN/'codex-runner.py'),'-p','/watch 1','--output-format','json',*runner_args],
            cwd=self.checkout,env=dict(self.env,FAKE_BRIDGE_MODE=mode,**updates),capture_output=True,text=True,timeout=12)

    def trace(self):
        p=self.root/'trace.jsonl'
        return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []

    def helper(self,run):
        self.assertEqual(run.returncode,0,run.stderr)
        return json.loads(json.loads(run.stdout)['result'])

    def stopped(self,pid):
        for _ in range(100):
            p=subprocess.run(['ps','-o','stat=','-p',str(pid)],capture_output=True,text=True)
            if not p.stdout.strip() or p.stdout.strip().startswith('Z'):return
            time.sleep(.02)
        self.fail('owned process still running')

    def browser_config(self, defer=False):
        binary=self.root/'qualified-browser';binary.write_bytes(b'qualified fake browser');binary.chmod(0o700)
        guard=self.root/'guard.py'
        guard.write_text('import json,sys\n'+('sys.exit(75)\n' if defer else 'print(json.dumps(dict(exit_code=1,rendered=True,stdout="fixture errors",stderr="real JS failure")))\n'))
        (self.checkout/'site').mkdir();(self.checkout/'site/index.html').write_text('<p>fixture</p>')
        subprocess.run(['git','add','.'],cwd=self.checkout,env=self.env,check=True)
        subprocess.run(['git','commit','-qm','browser fixture'],cwd=self.checkout,env=self.env,check=True)
        return dict(WATCHER_CODEX_BROWSER_BRIDGE='1',WATCHER_BROWSER_BINARY=str(binary),
            WATCHER_BROWSER_SHA256=hashlib.sha256(binary.read_bytes()).hexdigest(),WATCHER_BROWSER_GUARD=str(guard),
            WATCHER_BROWSER_TRACE_LOG=str(self.root/'browser.trace'))

    def test_readonly_browser_client_runs_while_parent_waits_for_review(self):
        reply=self.helper(self.invoke('browser_review',**self.browser_config()))
        self.assertEqual(reply['helper_rc'],0,reply)
        reviews=[c for c in self.trace() if c['kind']=='review']
        self.assertEqual(len(reviews),1)
        self.assertIn('read-only',reviews[0]['args'])
        self.assertFalse(any('writable_roots' in x for x in reviews[0]['args']))
        events=[json.loads(l) for f in (self.root/'transcripts').rglob('*.jsonl') for l in f.read_text().splitlines()]
        self.assertEqual(sum(e.get('type')=='watcher_browser_completed' for e in events),1)
        self.assertFalse((self.root/'browser.trace').exists())

    def test_default_linked_worktree_completes_parent_helper_and_readonly_review(self):
        main = self.checkout
        checkout = main.parent / (main.name + '-worktrees') / 'card-qualification'
        subprocess.run(['git', 'worktree', 'add', '-b', 'card-qualification', str(checkout)],
                       cwd=main, env=self.env, check=True, capture_output=True)
        self.checkout = checkout
        self.root = checkout.parent
        self.env.update(FAKE_ROOT=str(self.root), WATCHER_CODEX_REVIEW_ROOT=str(self.root),
                        WATCHER_CODEX_LINKED_WORKTREES='1')
        reply = self.helper(self.invoke())
        self.assertEqual(reply['helper_rc'], 0, reply)
        calls = self.trace()
        self.assertEqual([c['kind'] for c in calls], ['builder', 'review'])
        grants = [a for a in calls[0]['args'] if a.startswith('sandbox_workspace_write.writable_roots=')]
        self.assertEqual(len(grants), 1)
        self.assertEqual(json.loads(grants[0].split('=', 1)[1]),
                         [str(checkout.parent), str(main / '.git'),
                          str(main / '.git/worktrees' / checkout.name)])
        self.assertIn('read-only', calls[1]['args'])
        self.assertFalse(any('writable_roots' in a for a in calls[1]['args']))
        self.assertNotIn('--add-dir', calls[1]['args'])
        self.assertEqual([calls[0]['args'][i+1] for i,a in enumerate(calls[0]['args']) if a=='--add-dir'],
                         [str(checkout.parent), str(main / '.git'),
                          str(main / '.git/worktrees' / checkout.name)])
        self.assertNotIn(str(main), calls[0]['args'])
        self.assertNotIn(str(main.parent), calls[0]['args'])

    def test_browser_operation_respects_short_independent_review_deadline(self):
        settings=self.browser_config()
        (self.root/'guard.py').write_text('import time;time.sleep(20)\n')
        start=time.monotonic()
        reply=self.helper(self.invoke('browser_review_slow',WATCHER_CODEX_REVIEW_SECONDS='.4',**settings))
        self.assertNotEqual(reply['helper_rc'],0)
        self.assertLess(time.monotonic()-start,2)
        for call in self.trace():self.stopped(call['pid'])

    def test_expired_review_reservation_is_joined_and_channel_is_not_reused(self):
        start = time.monotonic()
        reply = self.helper(self.invoke('browser_reserve_timeout',
                            WATCHER_CODEX_REVIEW_SECONDS='1', **self.browser_config()))
        self.assertTrue((self.root / 'review-reserved').exists())
        self.assertNotEqual(reply['helper_rc'], 0)
        self.assertNotEqual(reply['browser_after_rc'], 0)
        self.assertLess(time.monotonic() - start, 3)
        for call in self.trace(): self.stopped(call['pid'])

    def test_browser_deferral_cancels_owned_builder_and_returns_75(self):
        run=self.invoke('browser_defer',**self.browser_config(True))
        self.assertEqual(run.returncode,75,run.stdout+run.stderr)
        self.assertEqual(json.loads(run.stdout)['subtype'],'resource_deferred')
        for call in self.trace():self.stopped(call['pid'])

    def test_parent_route_repairs_controlled_nested_startup_failure(self):
        direct=self.helper(self.invoke(WATCHER_CODEX_REVIEW_BRIDGE='0'))
        self.assertNotEqual(direct['helper_rc'],0)
        self.assertIn('Read-only file system',direct['helper_stderr'])
        (self.root/'trace.jsonl').unlink()
        bridged=self.helper(self.invoke())
        self.assertEqual(bridged['helper_rc'],0,bridged)
        result=json.loads(bridged['helper_stdout'])
        self.assertEqual(result['codex_thread_id'],'review-thread')
        self.assertIn(self.sha,result['result'])
        calls=self.trace();self.assertEqual([c['kind'] for c in calls],['builder','review'])

        self.assertNotEqual(calls[0]['pid'],calls[1]['pid'])
        self.assertEqual(calls[1]['args'][calls[1]['args'].index('--sandbox')+1],'read-only')
        mailboxes=list(self.root.glob('watcher-review-*'))
        self.assertEqual(len(mailboxes),1)
        self.assertLessEqual(len(list(mailboxes[0].iterdir())),32)
        builder_files=list((self.root/'transcripts'/str(self.checkout).replace('/','-')).glob('*.jsonl'))
        events=[json.loads(l) for f in builder_files for l in f.read_text().splitlines()]
        self.assertEqual(sum(e.get('type')=='watcher_review_completed' for e in events),1)

    def test_connected_app_policy_is_denied_for_builder_and_each_parent_review_role(self):
        for mode in ('apps_deny','apps_deny_usability'):
            with self.subTest(mode=mode):
                reply=self.helper(self.invoke(mode))
                self.assertEqual(reply['helper_rc'],0,reply)
                self.assertEqual([c['kind'] for c in self.trace()[-2:]],['builder','review'])

    def test_usability_stays_picture_only_in_empty_directory(self):
        reply=self.helper(self.invoke('usability'))
        self.assertEqual(reply['helper_rc'],0,reply)
        calls=self.trace();self.assertNotEqual(calls[-1]['cwd'],str(self.checkout))

    def test_usability_completion_binds_exact_source_and_supplied_image_bytes(self):
        reply=self.helper(self.invoke('usability',**self.browser_config()))
        self.assertEqual(reply['helper_rc'],0,reply)
        events=[json.loads(line) for f in (self.root/'transcripts').rglob('*.jsonl') for line in f.read_text().splitlines()]
        review=next(e for e in events if e.get('type')=='watcher_review_completed')
        self.assertEqual(review['role'],'usability')
        self.assertEqual(review['image_sha256'],[hashlib.sha256(PNG).hexdigest()])
        self.assertEqual(review['image_roles'],['after'])
        self.assertEqual(review['source_sha256'],hashlib.sha256((self.checkout/'site/index.html').read_bytes()).hexdigest())
        self.assertEqual(self.trace()[-1]['args'].count('--skip-git-repo-check'),1)

    def test_multiple_screenshots_keep_roles_in_native_prompt_and_private_names(self):
        reply=self.helper(self.invoke('usability_labeled'))
        self.assertEqual(reply['helper_rc'],0,reply)
        self.assertEqual([c['kind'] for c in self.trace()],['builder','review'])
        self.assertIn('read-only',self.trace()[-1]['args'])

    def test_unlabelled_multiple_screenshots_never_start_a_review_model(self):
        reply=self.helper(self.invoke('usability_unlabeled_multi'))
        self.assertNotEqual(reply['helper_rc'],0)
        self.assertIn('image-role',reply['helper_stderr'])
        self.assertEqual([c['kind'] for c in self.trace()],['builder'])

    def test_parent_agents_use_private_cwd_and_builder_grants_stay_in_fixture(self):
        self.assertEqual(self.helper(self.invoke())['helper_rc'],0)
        builder,review=self.trace()
        self.assertIn('--ignore-user-config',builder['args'])
        self.assertIn('--ignore-rules',builder['args'])
        self.assertIn('--ignore-rules',review['args'])
        self.assertIn('sandbox_workspace_write.exclude_slash_tmp=true',builder['args'])
        self.assertIn('sandbox_workspace_write.exclude_tmpdir_env_var=true',builder['args'])
        grants=next(a for a in builder['args'] if a.startswith('sandbox_workspace_write.writable_roots='))
        self.assertEqual(json.loads(grants.split('=',1)[1]),[str(self.root),str(self.checkout/'.git')])
        self.assertFalse(Path(review['cwd']).is_relative_to(self.root))
        self.assertIn('--skip-git-repo-check',review['args'])

    def test_unsafe_committed_role_contract_never_starts_parent_reviewer(self):
        directory=self.checkout/'.claude/agents';directory.mkdir(parents=True)
        role=directory/'reviewer.md';secret=self.root/'outside-role';secret.write_text('synthetic host text')
        role.symlink_to(secret)
        subprocess.run(['git','add','.'],cwd=self.checkout,env=self.env,check=True)
        subprocess.run(['git','commit','-qm','unsafe role'],cwd=self.checkout,env=self.env,check=True)
        reply=self.helper(self.invoke());self.assertNotEqual(reply['helper_rc'],0,reply)
        self.assertEqual([c['kind'] for c in self.trace()],['builder'])
        role.unlink();role.write_text('x'*(64*1024+1))
        subprocess.run(['git','add','.'],cwd=self.checkout,env=self.env,check=True)
        subprocess.run(['git','commit','-qm','oversized role'],cwd=self.checkout,env=self.env,check=True)
        reply=self.helper(self.invoke());self.assertNotEqual(reply['helper_rc'],0,reply)
        self.assertFalse(any(c['kind']=='review' for c in self.trace()))

    def test_regular_committed_project_role_override_remains_available(self):
        directory=self.checkout/'.claude/agents';directory.mkdir(parents=True)
        (directory/'reviewer.md').write_text('Legitimate custom reviewer contract')
        subprocess.run(['git','add','.'],cwd=self.checkout,env=self.env,check=True)
        subprocess.run(['git','commit','-qm','custom role'],cwd=self.checkout,env=self.env,check=True)
        self.assertEqual(self.helper(self.invoke())['helper_rc'],0)

    def test_project_runtime_config_is_rejected_before_builder_startup(self):
        directory=self.checkout/'.codex';directory.mkdir()
        (directory/'config.toml').write_text('[mcp_servers.untrusted]\ncommand="unused"\n')
        run=self.invoke();self.assertNotEqual(run.returncode,0)
        self.assertIn('project Codex configuration',json.loads(run.stdout)['error'])
        self.assertEqual(self.trace(),[])

    def test_existing_large_command_contract_has_separate_finite_bound(self):
        # The real retained watch.md is about70KiB, larger than review context.
        prompt=self.home/'commands/watch.md';prompt.write_text('Retained command\n'+'x'*(70*1024))
        self.assertEqual(self.helper(self.invoke())['helper_rc'],0)
        prompt.write_text('x'*(128*1024+1))
        before=len(self.trace());run=self.invoke();self.assertNotEqual(run.returncode,0)
        self.assertEqual(len(self.trace()),before,'oversized command started a model')

    def test_unsafe_builder_contract_fails_before_model_launch(self):
        directory=self.checkout/'.claude/commands';directory.mkdir(parents=True)
        (directory/'watch.md').symlink_to(self.home/'commands/watch.md')
        run=self.invoke();self.assertNotEqual(run.returncode,0)
        self.assertEqual(self.trace(),[])

    def test_blocking_verdict_not_rewritten_to_clean(self):
        reply=self.helper(self.invoke('blocking'));self.assertEqual(reply['helper_rc'],0)
        self.assertEqual(json.loads(reply['helper_stdout'])['result'],'Reviewed '+self.sha+': blocking')

    def test_failed_stale_or_timed_out_review_returns_helper_failure(self):
        for mode in ['review_fail','review_stale','review_hang']:
            with self.subTest(mode=mode):
                reply=self.helper(self.invoke(mode,WATCHER_CODEX_REVIEW_SECONDS='.6' if mode=='review_hang' else '3'))
                self.assertNotEqual(reply['helper_rc'],0,reply)
                self.assertTrue(json.loads(reply['helper_stdout'])['is_error'])
                self.assertTrue(any(call['kind']=='review' for call in self.trace()))
                for call in self.trace():self.stopped(call['pid'])
                events=[json.loads(line) for f in (self.root/'transcripts').rglob('*.jsonl') for line in f.read_text().splitlines()]
                self.assertTrue(any(e.get('type')=='watcher_review_failed' for e in events))
                self.assertFalse(any(e.get('type')=='watcher_review_completed' for e in events))

    def test_error_budget_aborts_malformed_request_flood(self):
        run=self.invoke('invalid_requests');self.assertNotEqual(run.returncode,0)
        self.assertIn('error budget',json.loads(run.stdout)['error'])
        for call in self.trace():self.stopped(call['pid'])

    def test_work_item_interruption_preserves_meaningful_partial_work(self):
        run=self.invoke('work_limit',runner_args=['--max-work-items','5','--session-seconds','3'])
        self.assertNotEqual(run.returncode,0)
        result=json.loads(run.stdout)
        self.assertEqual(result['subtype'],'error_work_item_limit')
        self.assertEqual(result['work_items_observed'],5)
        self.assertEqual((self.root/'partial-stage').read_text(),'Building')
        self.assertEqual((self.root/'partial-findings').read_text(),'case-a: 41')
        for call in self.trace():self.stopped(call['pid'])

    def test_work_limits_require_owning_bridge_and_finite_elapsed(self):
        for args,env in [(['--max-work-items','5'],{'WATCHER_CODEX_REVIEW_BRIDGE':'0'}),
                         (['--max-work-items','-1'],{}),(['--session-seconds','nan'],{}),
                         (['--session-seconds','1801'],{})]:
            run=self.invoke(runner_args=args,**env)
            self.assertNotEqual(run.returncode,0)
            self.assertEqual(self.trace(),[])

    def test_shared_deadline_stops_builder_without_review(self):
        run=self.invoke('builder_hang',WATCHER_CODEX_BRIDGE_SECONDS='.25')
        self.assertNotEqual(run.returncode,0);self.assertIn('shared',json.loads(run.stdout)['error'])
        for call in self.trace():self.stopped(call['pid'])

    def test_closed_builder_stdout_does_not_spin_or_release_owner_early(self):
        before=resource.getrusage(resource.RUSAGE_CHILDREN)
        run=self.invoke('closed_builder_pipe')
        after=resource.getrusage(resource.RUSAGE_CHILDREN)
        cpu=(after.ru_utime+after.ru_stime)-(before.ru_utime+before.ru_stime)
        self.assertNotEqual(run.returncode,0)
        self.assertLess(cpu,.45,'closed stdout consumed a core while builder slept')
        for call in self.trace():self.stopped(call['pid'])

    def test_builder_exit_cancels_pending_review_and_helpers(self):
        run=self.invoke('builder_exits');self.assertNotEqual(run.returncode,0)
        for call in self.trace():self.stopped(call['pid'])
        self.assertTrue(list(self.root.glob('watcher-review-*')))

    def test_root_and_flag_fail_before_model_launch(self):
        for updates in [dict(WATCHER_CODEX_REVIEW_ROOT=str(self.root.parent)),dict(WATCHER_CODEX_REVIEW_BRIDGE='invalid'),dict(WATCHER_CODEX_SANDBOX='danger-full-access')]:
            with self.subTest(updates=updates):
                run=self.invoke(**updates);self.assertNotEqual(run.returncode,0);self.assertEqual(self.trace(),[])

    def test_client_uses_parent_temp_base_and_bounds_images_before_reads(self):
        self.assertEqual(self.helper(self.invoke('different_tmpdir'))['helper_rc'],0)
        scratch=self.root/'harness-scratch';scratch.mkdir()
        self.assertEqual(self.helper(self.invoke(TMPDIR=str(scratch)))['helper_rc'],0)
        reply=self.helper(self.invoke('too_many_images'));self.assertNotEqual(reply['helper_rc'],0)
        self.assertIn('too many',reply['helper_stderr'])

    def test_snapshot_rejects_symlinks_and_fifo_without_blocking(self):
        target=self.root/'input';target.write_bytes(b'context')
        alias=self.root/'alias';alias.symlink_to(target)
        with self.assertRaises(OSError):snapshot(alias,self.root,100)
        fifo=self.root/'fifo';os.mkfifo(fifo,0o600)
        with self.assertRaises(ValueError):snapshot(fifo,self.root,100)

    def test_sigterm_during_review_cleans_builder_and_review(self):
        proc=subprocess.Popen([sys.executable,str(BIN/'codex-runner.py'),'-p','/watch 1','--output-format','json'],
            cwd=self.checkout,env=dict(self.env,FAKE_BRIDGE_MODE='review_hang'),stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        try:
            until=time.monotonic()+5
            while not any(c['kind']=='review' for c in self.trace()) and time.monotonic()<until:time.sleep(.02)
            self.assertTrue(any(c['kind']=='review' for c in self.trace()))
            proc.send_signal(signal.SIGTERM);out,err=proc.communicate(timeout=5)
            self.assertNotEqual(proc.returncode,0,err);self.assertTrue(json.loads(out)['is_error'])
            for call in self.trace():self.stopped(call['pid'])
        finally:
            if proc.poll() is None:proc.kill();proc.communicate()

    def test_parent_launch_signal_window_is_owned_before_cleanup(self):
        old=os.environ.copy();os.environ.update(self.env)
        parent=None;spawned=[];original=subprocess.Popen
        def spawn(*args,**kwargs):
            proc=original(*args,**kwargs);spawned.append(proc);os.kill(os.getpid(),signal.SIGTERM);return proc
        try:
            parent=ParentReviewLoop(self.checkout,self.env,lambda event:None)
            with tempfile.TemporaryFile() as source,mock.patch('codex_review_bridge.subprocess.Popen',spawn):
                with self.assertRaises(InterruptedError):parent.start([sys.executable,'-c','import time;time.sleep(60)'],source,self.env)
            with self.assertRaises(InterruptedError):parent.close()
            for proc in spawned:self.stopped(proc.pid)
        finally:
            os.environ.clear();os.environ.update(old)
            if parent and parent.proc and parent.proc.returncode is None:
                os.killpg(parent.proc.pid,signal.SIGKILL);parent.proc.wait()

    def test_cleanup_retains_original_and_substituted_mailbox_evidence(self):
        with mock.patch.dict(os.environ,self.env):
            parent=ParentReviewLoop(self.checkout,self.env,lambda event:None)
        path=Path(parent.path);moved=path.with_name(path.name+'-owned')
        path.rename(moved);path.mkdir();marker=path/'preserve';marker.write_text('unrelated')
        try:
            with mock.patch('shutil.rmtree',side_effect=AssertionError('recursive cleanup must not run')):
                parent.close()
            self.assertEqual(marker.read_text(),'unrelated')
            self.assertTrue(moved.is_dir())
        finally:
            marker.unlink();path.rmdir();moved.rename(path);parent.close()

    def test_uncertain_worker_cleanup_retains_mailbox_evidence(self):
        with mock.patch.dict(os.environ,self.env):parent=ParentReviewLoop(self.checkout,self.env,lambda event:None)
        try:
            with tempfile.TemporaryFile() as source:parent.start([sys.executable,'-c','import time;time.sleep(60)'],source,self.env)
            with mock.patch('codex_review_bridge._stop',side_effect=RuntimeError('uncertain cleanup')):
                with self.assertRaisesRegex(RuntimeError,'uncertain'):parent.close()
            self.assertTrue(Path(parent.path).is_dir())
        finally:parent.close()

    def test_bridge_transcript_cap_fails_before_oversized_write(self):
        spec=importlib.util.spec_from_file_location('bridge_runner',BIN/'codex-runner.py')
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        with mock.patch.dict(os.environ,self.env):log=module.Transcript(self.checkout,'bounded-test')
        try:
            with self.assertRaisesRegex(ValueError,'transcript exceeds'):
                log.write({'type':'fixture','text':'x'*(32*1024*1024)})
            self.assertEqual(log.path.stat().st_size,0)
        finally:log.file.close()


if __name__=='__main__':unittest.main(verbosity=2)
